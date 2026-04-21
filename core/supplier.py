import logging
import re
import ssl
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from typing import Optional
from urllib.parse import urljoin, urlparse, quote

from bs4 import BeautifulSoup

from config import (
    CONTACTS_PAGE_KEYWORDS, INN_PATTERN, KPP_PATTERN, KPP_COMBINED_PATTERN,
    EMAIL_PATTERN, REQUEST_TIMEOUT, USER_AGENTS,
)
from core.scraper import scrape_static, _executor, _ssl_ctx

logger = logging.getLogger(__name__)

# Паттерн юридического наименования
# В кавычках: ООО «Имя» / ООО "Имя"
# Без кавычек: ООО ИМЯ — первое слово с заглавной буквы, не более 4 слов
LEGAL_NAME_PATTERN = re.compile(
    r'((?:ООО|ОАО|ЗАО|АО|ПАО|ИП|НКО|МУП|ГУП|ФГУП)\s+'
    r'(?:[«"\'][\w\s\-]{2,60}[»"\'"]'                            # в кавычках
    r'|[А-ЯЁA-Z][\w\-]{0,}(?:\s+[А-ЯЁA-Z][\w\-]{0,}){0,3})'   # без кавычек: 1-4 слова с заглавной
    r')',
    re.UNICODE
)

# Паттерны меток «Наименование:» — более надёжны на странице контактов
_LABEL_NAME_PATTERNS = [
    re.compile(r'(?:сокращённое|сокращенное|полное)\s+наименование[:\s]+([^\n\r<]{3,80})', re.I),
    re.compile(r'наименование\s+(?:организации|юр\.?\s*лица)[:\s]+([^\n\r<]{3,80})', re.I),
]

# Стоп-слова — адрес обрезается на них
_ADDR_STOP = re.compile(
    r'\b(?:ИНН|КПП|ОГРН|ОКПО|ОКВЭД|БИК|р/с|р\.с\.|к/с|к\.с\.|тел|email|www\.|http)'
    r'|\+7[\s(]'        # телефоны вида +7 (xxx)
    r'|\(\d{3,4}\)',    # телефоны вида (код)
    re.IGNORECASE
)

# Паттерн юридического адреса — только явные метки «юридический» или индекс
ADDRESS_PATTERNS = [
    # «Юридический адрес:» или «Юр. адрес:»
    re.compile(r'юр(?:идический)?\.?\s*адрес[:\s]+([^\n\r<]{10,200})', re.IGNORECASE),
    # «Адрес местонахождения:»
    re.compile(r'адрес\s+местонахождения[:\s]+([^\n\r<]{10,200})', re.IGNORECASE),
    # «Юридический:» без слова «адрес» (как на tinko-sb.ru/kontaktu/)
    re.compile(r'юридический\s*:\s+([^\n\r<]{10,200})', re.IGNORECASE),
    # Адрес по почтовому индексу: «123456, г. Москва, ул. ...»
    re.compile(r'(\d{6},\s*(?:г\.|город|гор\.)\s*\S+[^\n\r<,]{5,},[^\n\r<]{5,150})', re.IGNORECASE),
]


async def get_supplier_info(product_url: str, session=None) -> dict:
    """
    Извлекает реквизиты поставщика.

    Стратегия:
    1. Сайт поставщика (товарная + контактная страница) → legal_name, email
    2. Реестры ЕГРЮЛ (rusprofile.ru → zachestnyibiznes.ru) → inn, kpp, legal_address, legal_name
    3. Поиск по домену в реестре (если имя не распознано)
    4. Запасной regex по тексту сайта (если реестры пусты)
    """
    parsed = urlparse(product_url)
    base = f'{parsed.scheme}://{parsed.netloc}'

    info = {
        'legal_name':    None,
        'inn':           None,
        'kpp':           None,
        'legal_address': None,
        'website':       base,
        'email':         None,
    }

    # ── Уровень 1: страница товара → только имя и email ───────────────────────
    soup = await scrape_static(product_url)
    if soup:
        _extract_name_email(soup, info)

    # ── Уровень 2: страница контактов → только имя и email ────────────────────
    contacts_soup = None
    contacts_url = await _find_contacts_url(soup, base)
    if contacts_url and contacts_url != product_url:
        logger.info(f'Contacts page: {contacts_url}')
        contacts_soup = await scrape_static(contacts_url)
        if contacts_soup:
            tmp = {'legal_name': None, 'email': None}
            _extract_name_email(contacts_soup, tmp)
            for k in ('legal_name', 'email'):
                if tmp[k]:
                    info[k] = tmp[k]

    # ── Уровень 3: реестры ЕГРЮЛ — основной источник реквизитов ──────────────
    if info['legal_name']:
        logger.info(f'Querying registries for: {info["legal_name"]}')
        registry = await _query_registries(info['legal_name'])
        if registry:
            for key in ('inn', 'kpp', 'legal_address', 'legal_name'):
                if registry.get(key):
                    info[key] = registry[key]

    # ── Уровень 3b: поиск по домену (если имя не найдено) ─────────────────────
    if not info['legal_name']:
        logger.info(f'Trying domain search for: {parsed.netloc}')
        domain_result = await _query_by_domain(parsed.netloc)
        if domain_result:
            for key, val in domain_result.items():
                if not info.get(key) and val:
                    info[key] = val

    # ── Уровень 4: запасной regex по тексту сайта (если реестры пусты) ────────
    if not info['inn']:
        for s in filter(None, [soup, contacts_soup]):
            _extract_legal_fallback(s, info)
            if info['inn']:
                break

    return info


# ── Извлечение имени и email с сайта ─────────────────────────────────────────

def _extract_name_email(soup: BeautifulSoup, info: dict):
    """Извлекает только legal_name и email из HTML (для сайта поставщика)."""
    text = soup.get_text(separator=' ', strip=True)

    # Email — сначала из <a href="mailto:">
    if not info['email']:
        skip = ('example', 'test@', 'noreply', 'no-reply', '@sentry', '@favicon')
        for a in soup.find_all('a', href=True):
            href = a['href']
            if href.lower().startswith('mailto:'):
                candidate = href[7:].split('?')[0].strip()
                if '@' in candidate and not any(s in candidate.lower() for s in skip):
                    info['email'] = candidate
                    break

    if not info['email']:
        skip = ('example', 'test@', 'noreply', 'no-reply', '@sentry', '@favicon')
        for email in re.findall(EMAIL_PATTERN, text):
            if not any(s in email.lower() for s in skip):
                info['email'] = email
                break

    if not info['legal_name']:
        # 1. Метка «Наименование организации:» / «Сокращённое наименование:»
        for label_pat in _LABEL_NAME_PATTERNS:
            m = label_pat.search(text)
            if m:
                candidate = _clean_legal_name(m.group(1).strip())
                if candidate:
                    info['legal_name'] = candidate
                    break

    if not info['legal_name']:
        # 2. Имя рядом с ИНН (в окне ±400 символов)
        inn_m = re.search(INN_PATTERN, text, re.IGNORECASE)
        if inn_m:
            start = max(0, inn_m.start() - 400)
            window = text[start:inn_m.start() + 20]
            m = LEGAL_NAME_PATTERN.search(window)
            if m:
                info['legal_name'] = _clean_legal_name(m.group(1))

    if not info['legal_name']:
        # 3. Первое совпадение в тексте (запасной вариант)
        m = LEGAL_NAME_PATTERN.search(text)
        if m:
            info['legal_name'] = _clean_legal_name(m.group(1))


# ── Запасной парсинг реквизитов с сайта ──────────────────────────────────────

def _extract_legal_fallback(soup: BeautifulSoup, info: dict):
    """Запасной парсинг ИНН/КПП/адреса через regex (если реестры пусты)."""
    text = soup.get_text(separator=' ', strip=True)

    if not info['inn']:
        m = re.search(INN_PATTERN, text, re.IGNORECASE)
        if m and len(m.group(1)) in (10, 12):
            info['inn'] = m.group(1)

    if not info['kpp']:
        m = re.search(KPP_PATTERN, text, re.IGNORECASE)
        if m and len(m.group(1)) == 9:
            info['kpp'] = m.group(1)

    if not info['kpp']:
        m = re.search(KPP_COMBINED_PATTERN, text, re.IGNORECASE)
        if m and len(m.group(1)) == 9:
            info['kpp'] = m.group(1)

    if not info['legal_address']:
        addr_el = soup.find(attrs={'itemprop': 'address'})
        if addr_el:
            addr = _trim_address(addr_el.get_text(separator=' ', strip=True))
            if addr:
                info['legal_address'] = addr

    if not info['legal_address']:
        for pat in ADDRESS_PATTERNS:
            m = pat.search(text)
            if m:
                addr = _trim_address(m.group(1))
                if addr:
                    info['legal_address'] = addr
                    break


def _clean_legal_name(raw: str) -> Optional[str]:
    # Обрезаем на первом реквизите или заголовке раздела
    m = re.search(
        r'\s+(?:ИНН|КПП|ОГРН|ОКПО|ОКВЭД|р/с|тел|email'
        r'|юридический|фактический|почтовый|адрес|контакт|реквизит|сообщить)',
        raw, re.IGNORECASE
    )
    if m:
        raw = raw[:m.start()]
    # Убираем угловые кавычки полностью, нормализуем пробелы
    result = re.sub(r'[«»]', '', raw)
    result = re.sub(r'\s+', ' ', result).strip().strip('"\'')
    # Часть после формы (ООО/ИП/...) должна содержать ≥ 2 буквы
    name_part = re.sub(r'^(?:ООО|ОАО|ЗАО|АО|ПАО|ИП|НКО|МУП|ГУП|ФГУП)\s+', '', result, flags=re.I)
    if len(re.findall(r'[а-яёА-ЯЁa-zA-Z]', name_part)) < 2:
        return None
    return result


def _trim_address(raw: str) -> Optional[str]:
    """Обрезает адрес на первом стоп-слове (ИНН, КПП, ОГРН, телефон и т.п.)."""
    raw = raw.strip()
    # Убираем лидирующие метки: «Адрес:», «Юридический:» и т.п.
    raw = re.sub(r'^(?:адрес|юр(?:идический)?|фактический|почтовый)[:\s]+', '', raw, flags=re.IGNORECASE).strip()
    m = _ADDR_STOP.search(raw)
    if m:
        raw = raw[:m.start()].strip()
    raw = raw.rstrip(',; ')
    return raw if len(raw) > 8 else None


# ── Поиск страницы контактов ──────────────────────────────────────────────────

async def _find_contacts_url(
    soup: Optional[BeautifulSoup],
    base: str,
) -> Optional[str]:
    """
    Ищет URL страницы контактов / реквизитов.
    Сначала из ссылок на странице, потом по типичным путям.
    """
    seen: set = set()
    candidates: list = []

    def _add(url: str):
        if url not in seen:
            seen.add(url)
            candidates.append(url)

    base_host = urlparse(base).netloc
    _REKVIZITY_KW = ('реквизит', 'rekvizit', 'requisit')

    # 1. Ссылки с «реквизиты» в href/тексте — наиболее специфичны
    if soup:
        for a in soup.find_all('a', href=True):
            raw_href = a['href']
            text_lower = a.get_text(strip=True).lower()
            if any(kw in raw_href.lower() or kw in text_lower for kw in _REKVIZITY_KW):
                full = urljoin(base, raw_href)
                if urlparse(full).netloc == base_host:
                    _add(full)

    # 2. Hardcoded пути для реквизитов (приоритет перед общими «контакты»)
    for path in ('/rekvizity', '/rekviziti', '/requisites', '/kontaktu', '/kontaktu/'):
        _add(urljoin(base, path))

    # 3. Остальные контактные ссылки из навигации
    if soup:
        for a in soup.find_all('a', href=True):
            raw_href = a['href']
            href_lower = raw_href.lower()
            text_lower = a.get_text(strip=True).lower()
            if any(kw in href_lower or kw in text_lower for kw in CONTACTS_PAGE_KEYWORDS):
                full = urljoin(base, raw_href)
                if urlparse(full).netloc == base_host:
                    _add(full)

    # 4. Остальные hardcoded пути
    for path in (
        '/contacts', '/kontakty', '/contact',
        '/o-kompanii', '/about', '/about/contacts',
        '/about-company', '/o-nas', '/info', '/company',
    ):
        _add(urljoin(base, path))

    # 5. Проверяем первые 12 кандидатов
    import asyncio
    loop = asyncio.get_event_loop()
    for url in candidates[:12]:
        ok = await loop.run_in_executor(_executor, _check_url_sync, url)
        if ok:
            return url

    return None


def _check_url_sync(url: str) -> bool:
    """Синхронная проверка доступности URL через urllib."""
    try:
        req = urllib.request.Request(url, headers={'User-Agent': USER_AGENTS[0]})
        with urllib.request.urlopen(req, context=_ssl_ctx, timeout=8) as resp:
            ct = resp.headers.get('Content-Type', '')
            return resp.status == 200 and 'text/html' in ct
    except Exception:
        return False


# ── Запросы к реестрам юридических лиц ───────────────────────────────────────

async def _query_registries(company_name: str) -> Optional[dict]:
    """Последовательно запрашивает реестры: rusprofile.ru → zachestnyibiznes.ru."""
    result = await _query_rusprofile(company_name)
    if result and result.get('inn'):
        logger.info(f'rusprofile: INN={result["inn"]}')
        return result
    result = await _query_zachestnyibiznes(company_name)
    if result and result.get('inn'):
        logger.info(f'zachestnyibiznes: INN={result["inn"]}')
    return result


# ── rusprofile.ru ──────────────────────────────────────────────────────────────

def _rusprofile_sync(company_name: str) -> Optional[dict]:
    """Синхронный запрос к rusprofile.ru (запускается в executor)."""
    try:
        clean = re.sub(r'ООО|ОАО|ЗАО|АО|ПАО|ИП|НКО|[«»"\']', '', company_name).strip()
        if len(clean) < 3:
            clean = company_name

        url = f'https://www.rusprofile.ru/search?query={quote(clean)}&type=ul'
        req = urllib.request.Request(url, headers={
            'User-Agent': USER_AGENTS[0],
            'Accept-Language': 'ru-RU,ru;q=0.9',
            'Accept': 'text/html',
        })
        with urllib.request.urlopen(req, context=_ssl_ctx, timeout=REQUEST_TIMEOUT) as resp:
            if resp.status != 200:
                return None
            html = resp.read().decode('utf-8', errors='replace')

        soup = BeautifulSoup(html, 'lxml')
        return _parse_rusprofile_card(soup)
    except Exception as e:
        logger.debug(f'rusprofile query failed: {e}')
        return None


async def _query_rusprofile(company_name: str) -> Optional[dict]:
    import asyncio
    loop = asyncio.get_event_loop()
    return await loop.run_in_executor(_executor, _rusprofile_sync, company_name)


def _parse_rusprofile_card(soup: BeautifulSoup) -> Optional[dict]:
    """Парсит первую карточку компании на rusprofile.ru через regex."""
    result = {}
    full_text = soup.get_text(separator=' ', strip=True)

    # Находим первое упоминание ИНН на странице
    inn_m = re.search(r'ИНН[:\s]*(\d{10,12})', full_text)
    if not inn_m:
        return None

    result['inn'] = inn_m.group(1)

    # Смотрим в окне ±600 символов вокруг ИНН
    start = max(0, inn_m.start() - 600)
    end = min(len(full_text), inn_m.end() + 600)
    window = full_text[start:end]

    kpp_m = re.search(r'КПП[:\s]*(\d{9})', window)
    if kpp_m:
        result['kpp'] = kpp_m.group(1)

    # Наименование — в тексте ДО ИНН
    pre_inn = full_text[start:inn_m.start()]
    name_m = LEGAL_NAME_PATTERN.search(pre_inn)
    if name_m:
        result['legal_name'] = _clean_legal_name(name_m.group(1))

    # Если не нашли через regex — пробуем CSS-классы
    if not result.get('legal_name'):
        for cls_pat in (r'company.?name', r'org.?name', r'title', r'name'):
            el = soup.find(class_=re.compile(cls_pat, re.I))
            if el:
                cleaned = _clean_legal_name(el.get_text(strip=True))
                if cleaned:
                    result['legal_name'] = cleaned
                    break

    # Адрес — ищем 6-значный индекс
    addr_m = re.search(
        r'(\d{6},\s*(?:г\.|город|гор\.)\s*\S+[^,\n]{5,},[^,\n]{5,150})',
        window
    )
    if addr_m:
        addr = _trim_address(addr_m.group(1))
        if addr:
            result['legal_address'] = addr

    return result if result else None


# ── zachestnyibiznes.ru ────────────────────────────────────────────────────────

def _zachestnyibiznes_sync(query: str) -> Optional[dict]:
    """Синхронный запрос к zachestnyibiznes.ru (запускается в executor)."""
    try:
        url = f'https://zachestnyibiznes.ru/search?query={quote(query)}'
        req = urllib.request.Request(url, headers={
            'User-Agent': USER_AGENTS[0],
            'Accept-Language': 'ru-RU,ru;q=0.9',
            'Accept': 'text/html',
        })
        with urllib.request.urlopen(req, context=_ssl_ctx, timeout=REQUEST_TIMEOUT) as resp:
            if resp.status != 200:
                return None
            html = resp.read().decode('utf-8', errors='replace')

        soup = BeautifulSoup(html, 'lxml')
        return _parse_zachestnyibiznes_page(soup)
    except Exception as e:
        logger.debug(f'zachestnyibiznes query failed: {e}')
        return None


async def _query_zachestnyibiznes(company_name: str) -> Optional[dict]:
    import asyncio
    clean = re.sub(r'ООО|ОАО|ЗАО|АО|ПАО|ИП|НКО|[«»"\']', '', company_name).strip()
    if len(clean) < 3:
        clean = company_name
    loop = asyncio.get_event_loop()
    return await loop.run_in_executor(_executor, _zachestnyibiznes_sync, clean)


def _parse_zachestnyibiznes_page(soup: BeautifulSoup) -> Optional[dict]:
    """Парсит первую карточку компании на zachestnyibiznes.ru через regex."""
    result = {}
    full_text = soup.get_text(separator=' ', strip=True)

    inn_m = re.search(r'ИНН[:\s]*(\d{10,12})', full_text)
    if not inn_m:
        return None

    result['inn'] = inn_m.group(1)

    start = max(0, inn_m.start() - 600)
    end = min(len(full_text), inn_m.end() + 600)
    window = full_text[start:end]

    kpp_m = re.search(r'КПП[:\s]*(\d{9})', window)
    if kpp_m:
        result['kpp'] = kpp_m.group(1)

    pre_inn = full_text[start:inn_m.start()]
    name_m = LEGAL_NAME_PATTERN.search(pre_inn)
    if name_m:
        result['legal_name'] = _clean_legal_name(name_m.group(1))

    addr_m = re.search(
        r'(\d{6},\s*(?:г\.|город|гор\.)\s*\S+[^,\n]{5,},[^,\n]{5,150})',
        window
    )
    if addr_m:
        addr = _trim_address(addr_m.group(1))
        if addr:
            result['legal_address'] = addr

    return result if result else None


# ── Поиск по домену ────────────────────────────────────────────────────────────

def _by_domain_sync(netloc: str) -> Optional[dict]:
    """Ищет компанию по домену в zachestnyibiznes.ru."""
    domain = netloc.replace('www.', '')
    return _zachestnyibiznes_sync(domain)


async def _query_by_domain(netloc: str) -> Optional[dict]:
    import asyncio
    loop = asyncio.get_event_loop()
    return await loop.run_in_executor(_executor, _by_domain_sync, netloc)
