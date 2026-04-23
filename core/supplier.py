import asyncio
import logging
import re
import urllib.request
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
    r'\b(?:ИНН|КПП|ОГРН|ОКПО|ОКВЭД|БИК|р/с|р\.с\.|к/с|к\.с\.|тел|email|www\.|http|[Фф]актический)'
    r'|\+7[\s(]'        # телефоны вида +7 (xxx)
    r'|\(\d{3,4}\)',    # телефоны вида (код)
    re.IGNORECASE
)

# Кеш реквизитов: domain → info dict. Живёт в рамках одного запуска.
_supplier_cache: dict = {}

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
    domain = parsed.netloc

    # Кеш: один и тот же поставщик продаёт разные товары — реквизиты не меняются
    if domain in _supplier_cache:
        cached = _supplier_cache[domain].copy()
        cached['website'] = base
        logger.debug(f'supplier cache hit: {domain}')
        return cached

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

    # ── Уровень 2: перебираем контактные страницы, берём с лучшим контентом ────
    contacts_soup = None
    candidates = _get_contact_candidates(soup, base)
    best_score = -1
    best_tmp: Optional[dict] = None

    for cand_url in candidates[:8]:
        if cand_url == product_url:
            continue
        cand_soup = await scrape_static(cand_url)
        if not cand_soup:
            continue
        score = _score_contacts_page(cand_soup)
        tmp = {'legal_name': None, 'email': None}
        _extract_name_email(cand_soup, tmp)
        if score > best_score and (tmp['legal_name'] or tmp['email']):
            best_score = score
            best_tmp = tmp
            contacts_soup = cand_soup
            logger.info(f'Contacts page (score={score}): {cand_url}')

    if best_tmp:
        for k in ('legal_name', 'email'):
            if best_tmp[k]:
                info[k] = best_tmp[k]

    # ── Уровень 3: реестры ЕГРЮЛ — основной источник реквизитов ──────────────
    if info['legal_name']:
        # Ищем ИНН на сайте поставщика — используем как hint для разрешения дублей
        _inn_hint: Optional[str] = None
        for _s in filter(None, [contacts_soup, soup]):
            _m = re.search(INN_PATTERN, _s.get_text(separator=' '), re.I)
            if _m and len(_m.group(1)) in (10, 12):
                _inn_hint = _m.group(1)
                break

        _hint_info = f' (INN hint: {_inn_hint})' if _inn_hint else ''
        logger.info(f'Querying registries for: {info["legal_name"]}{_hint_info}')
        registry = await _query_registries(info['legal_name'], inn_hint=_inn_hint)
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
            # Если нашли ИНН но нет КПП/адреса — запрашиваем rusprofile по ИНН
            if info.get('inn') and not info.get('kpp'):
                rp = await _query_rusprofile_by_inn(info['inn'])
                if rp:
                    for key in ('kpp', 'legal_address', 'legal_name'):
                        if rp.get(key) and not info.get(key):
                            info[key] = rp[key]

    # ── Уровень 4: запасной regex по тексту сайта (если реестры пусты) ────────
    if not info['inn']:
        for s in filter(None, [soup, contacts_soup]):
            _extract_legal_fallback(s, info)
            if info['inn']:
                break

    # Сохраняем в кеш (даже частичный результат — лучше чем повторный запрос)
    _supplier_cache[domain] = info.copy()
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

def _get_contact_candidates(soup: Optional[BeautifulSoup], base: str) -> list:
    """
    Возвращает упорядоченный список URL-кандидатов страниц контактов/реквизитов.
    Порядок: ссылки из навигации (конкретны для сайта) → hardcoded пути (общие).
    HTTP-проверку не выполняет — вызывающий код сам выбирает лучшую страницу.
    """
    seen: set = set()
    candidates: list = []

    _SKIP_SEGMENTS = re.compile(
        r'/(?:jobs?|vacanc|career|catalog|products?|news|blog|articles?|shop|order|basket|cart|'
        r'review|forum|faq|support|help|search|sitemap|privacy|terms|policy|payment|delivery|'
        r'partners?|dealer|vacancy|vacansii|promo|specials?)(?:/|$)',
        re.I,
    )

    def _add(url: str):
        if url not in seen and not _SKIP_SEGMENTS.search(url):
            seen.add(url)
            candidates.append(url)

    base_host = urlparse(base).netloc
    _REKVIZITY_KW = ('реквизит', 'rekvizit', 'requisit')

    if soup:
        # 1. Ссылки с «реквизиты» в href/тексте (наиболее специфичны)
        for a in soup.find_all('a', href=True):
            raw_href = a['href']
            text_lower = a.get_text(strip=True).lower()
            if any(kw in raw_href.lower() or kw in text_lower for kw in _REKVIZITY_KW):
                full = urljoin(base, raw_href)
                if urlparse(full).netloc == base_host:
                    _add(full)

        # 2. Прочие контактные ссылки из навигации
        for a in soup.find_all('a', href=True):
            raw_href = a['href']
            href_lower = raw_href.lower()
            text_lower = a.get_text(strip=True).lower()
            if any(kw in href_lower or kw in text_lower for kw in CONTACTS_PAGE_KEYWORDS):
                full = urljoin(base, raw_href)
                if urlparse(full).netloc == base_host:
                    _add(full)

    # 3. Hardcoded пути реквизитов (дополняют навигацию)
    for path in (
        '/rekvizity', '/rekviziti', '/requisites',
        '/kontaktu', '/kontaktu/',
        '/contacts', '/kontakty', '/contact',
        '/about/contacts', '/about/contact', '/about/rekvizity',
        '/o-kompanii', '/about', '/about-company', '/o-nas', '/info', '/company',
    ):
        _add(urljoin(base, path))

    return candidates


def _score_contacts_page(soup: BeautifulSoup) -> int:
    """
    Оценивает насколько страница содержит полезные реквизиты.
    Чем выше оценка, тем надёжнее источник для legal_name и email.
    """
    text = soup.get_text(separator=' ', strip=True)
    score = 0
    # Явные метки наименования — самый надёжный сигнал
    if any(p.search(text) for p in _LABEL_NAME_PATTERNS):
        score += 3
    # Наличие ИНН
    if re.search(INN_PATTERN, text, re.I):
        score += 2
    # Юридическое лицо (ООО/АО и т.п.) надёжнее ИП
    if re.search(r'\b(?:ООО|ОАО|ЗАО|АО|ПАО|НКО|МУП|ГУП)\b', text):
        score += 2
    # Метка адреса
    if re.search(r'(?:юридический|фактический)\s+адрес', text, re.I):
        score += 1
    # Email на странице
    if soup.find('a', href=re.compile(r'^mailto:', re.I)):
        score += 1
    return score


# ── Запросы к реестрам юридических лиц ───────────────────────────────────────

def _names_compatible(query: str, result_name: str) -> bool:
    """
    Проверяет, что название компании из реестра совместимо с поисковым запросом.
    Использует пересечение значимых токенов (≥4 буквы, без организационной формы).
    """
    if not result_name:
        return True  # нечего проверять — пропускаем

    def significant_tokens(s: str) -> set:
        s = re.sub(r'[«»"\']', '', s)
        s = re.sub(r'\b(?:ООО|ОАО|ЗАО|АО|ПАО|ИП|НКО|МУП|ГУП|ФГУП)\b', '', s, flags=re.I)
        return {t.upper() for t in re.findall(r'[а-яёА-ЯЁa-zA-Z]{4,}', s)}

    q_tokens = significant_tokens(query)
    r_tokens = significant_tokens(result_name)

    if not q_tokens:
        return True  # имя состоит только из формы (ООО/ИП) — нечего сравнивать

    return bool(q_tokens & r_tokens)


async def _query_registries(
    company_name: str,
    inn_hint: Optional[str] = None,
) -> Optional[dict]:
    """
    Последовательно запрашивает реестры: rusprofile.ru → zachestnyibiznes.ru.
    inn_hint: ИНН, найденный на сайте поставщика.
    Если hint есть — сразу ищем по нему в rusprofile (точный результат, без
    риска перепутать компанию). Это приоритетнее поиска по названию.
    """
    # Приоритет: ИНН hint → rusprofile напрямую по ИНН
    if inn_hint:
        result = await _query_rusprofile_by_inn(inn_hint)
        if result and result.get('inn'):
            logger.info(f'rusprofile by INN hint: INN={result["inn"]}')
            return result

    # Поиск по названию через rusprofile
    result = await _query_rusprofile(company_name, inn_hint=inn_hint)
    if result and result.get('inn'):
        logger.info(f'rusprofile: INN={result["inn"]}')
        return result

    # Поиск по названию через zachestnyibiznes
    result = await _query_zachestnyibiznes(company_name)
    if result and result.get('inn'):
        if _names_compatible(company_name, result.get('legal_name', '')):
            logger.info(f'zachestnyibiznes: INN={result["inn"]}')
            # Если КПП не нашёлся — ищем rusprofile напрямую по ИНН (точный поиск)
            if not result.get('kpp'):
                rp = await _query_rusprofile_by_inn(result['inn'])
                if rp and rp.get('kpp'):
                    result['kpp'] = rp['kpp']
                    if rp.get('legal_address') and not result.get('legal_address'):
                        result['legal_address'] = rp['legal_address']
            return result
        logger.debug(f'zachestnyibiznes mismatch: {company_name!r} → {result.get("legal_name")!r}')

    return None


# ── rusprofile.ru ──────────────────────────────────────────────────────────────

def _fetch_html_sync(url: str) -> Optional[str]:
    """Синхронный HTTP GET, возвращает HTML или None."""
    try:
        req = urllib.request.Request(url, headers={
            'User-Agent': USER_AGENTS[0],
            'Accept-Language': 'ru-RU,ru;q=0.9',
            'Accept': 'text/html',
        })
        with urllib.request.urlopen(req, context=_ssl_ctx, timeout=REQUEST_TIMEOUT) as resp:
            if resp.status != 200:
                return None
            return resp.read().decode('utf-8', errors='replace')
    except Exception:
        return None


def _find_rusprofile_links(soup: BeautifulSoup) -> list:
    """Находит ссылки /id/... на детальные карточки из страницы поиска rusprofile."""
    links = []
    seen: set = set()
    for a in soup.find_all('a', href=True):
        href = a['href']
        if re.match(r'^/id/\d+$', href):
            full = f'https://www.rusprofile.ru{href}'
            if full not in seen:
                seen.add(full)
                links.append(full)
    return links


def _parse_rusprofile_detail(soup: BeautifulSoup) -> Optional[dict]:
    """
    Парсит детальную страницу компании rusprofile.ru по стабильным id-атрибутам:
    #clip_inn, #clip_kpp, #clip_address, h1[itemprop=name].
    """
    result = {}

    inn_el = soup.find(id='clip_inn')
    if inn_el:
        inn = inn_el.get_text(strip=True)
        if re.match(r'^\d{10,12}$', inn):
            result['inn'] = inn

    kpp_el = soup.find(id='clip_kpp')
    if kpp_el:
        kpp = kpp_el.get_text(strip=True)
        if re.match(r'^\d{9}$', kpp):
            result['kpp'] = kpp

    h1 = soup.find('h1', attrs={'itemprop': 'name'})
    if h1:
        name = _clean_legal_name(h1.get_text(strip=True))
        if name:
            result['legal_name'] = name

    addr_el = soup.find(id='clip_address')
    if addr_el:
        for tag in addr_el.find_all(['meta', 'button']):
            tag.decompose()
        for tag in addr_el.find_all(class_='copy_button'):
            tag.decompose()
        addr = re.sub(r'\s+', ' ', addr_el.get_text(separator='', strip=True)).strip()
        addr = re.sub(r',(?!\s)', ', ', addr)   # добавляем пробел после запятой если его нет
        addr = _trim_address(addr)
        if addr:
            result['legal_address'] = addr

    return result if result.get('inn') else None


def _rusprofile_sync(company_name: str, inn_hint: Optional[str] = None) -> Optional[dict]:
    """
    Ищет компанию на rusprofile.ru через детальные страницы /id/...

    Стратегия выбора при нескольких результатах:
    - Если передан inn_hint (ИНН найден на сайте поставщика) → точное совпадение по ИНН
    - Иначе → первая карточка с совместимым названием компании
    """
    try:
        clean = re.sub(r'ООО|ОАО|ЗАО|АО|ПАО|ИП|НКО|[«»"\']', '', company_name).strip()
        if len(clean) < 3:
            clean = company_name

        search_html = _fetch_html_sync(
            f'https://www.rusprofile.ru/search?query={quote(clean)}&type=ul'
        )
        if not search_html:
            return None

        search_soup = BeautifulSoup(search_html, 'lxml')
        detail_links = _find_rusprofile_links(search_soup)

        if not detail_links:
            logger.debug('rusprofile: no detail links in search results')
            return None

        if inn_hint:
            # Точный поиск: ищем карточку с нужным ИНН (до 5 результатов)
            for link in detail_links[:5]:
                html = _fetch_html_sync(link)
                if not html:
                    continue
                result = _parse_rusprofile_detail(BeautifulSoup(html, 'lxml'))
                if result and result.get('inn') == inn_hint:
                    logger.debug(f'rusprofile: matched by INN hint {inn_hint}')
                    return result
            return None  # hint не совпал ни с одной карточкой

        # Без hint: берём первую карточку с совместимым названием
        for link in detail_links[:3]:
            html = _fetch_html_sync(link)
            if not html:
                continue
            result = _parse_rusprofile_detail(BeautifulSoup(html, 'lxml'))
            if result and _names_compatible(company_name, result.get('legal_name', '')):
                return result

        return None

    except Exception as e:
        logger.debug(f'rusprofile query failed: {e}')
        return None


async def _query_rusprofile(company_name: str, inn_hint: Optional[str] = None) -> Optional[dict]:
    loop = asyncio.get_event_loop()
    return await loop.run_in_executor(_executor, _rusprofile_sync, company_name, inn_hint)


def _rusprofile_by_inn_sync(inn: str) -> Optional[dict]:
    """Прямой поиск на rusprofile.ru по ИНН — возвращает первую (головную) карточку."""
    try:
        search_html = _fetch_html_sync(
            f'https://www.rusprofile.ru/search?query={inn}&type=ul'
        )
        if not search_html:
            return None
        search_soup = BeautifulSoup(search_html, 'lxml')
        detail_links = _find_rusprofile_links(search_soup)
        if not detail_links:
            return None
        html = _fetch_html_sync(detail_links[0])
        if not html:
            return None
        result = _parse_rusprofile_detail(BeautifulSoup(html, 'lxml'))
        if result and result.get('inn') == inn:
            return result
        return None
    except Exception as e:
        logger.debug(f'rusprofile by INN failed: {e}')
        return None


async def _query_rusprofile_by_inn(inn: str) -> Optional[dict]:
    loop = asyncio.get_event_loop()
    return await loop.run_in_executor(_executor, _rusprofile_by_inn_sync, inn)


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
    loop = asyncio.get_event_loop()
    return await loop.run_in_executor(_executor, _by_domain_sync, netloc)
