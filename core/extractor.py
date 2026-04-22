import json
import logging
import re
from typing import Optional
from urllib.parse import urlparse

from bs4 import BeautifulSoup

from config import PRICE_PATTERN, UNIT_PATTERNS

logger = logging.getLogger(__name__)


def extract_product_data(soup: BeautifulSoup, url: str) -> dict:
    """Извлекает данные товара со страницы."""
    return {
        'name':      extract_name(soup, url),
        'unit':      extract_unit(soup),
        'price':     extract_price(soup),
        'has_image': check_has_image(soup),
        'url':       url,
    }


# Типы JSON-LD, которые содержат товар (не организацию / сайт)
_PRODUCT_TYPES = {
    'Product', 'ProductGroup', 'ItemPage', 'Offer',
    'IndividualProduct', 'SomeProducts',
}
# Признаки, что name — это название компании, а не товара
_COMPANY_NAME_RE = re.compile(
    r'^(ООО|ОАО|ЗАО|АО|ПАО|ИП|НКО|ФГУП|МУП)\s', re.IGNORECASE
)
# Навигационные слова, которые h1 может содержать на хлебных крошках
_NAV_WORDS = {'главная', 'home', 'каталог', 'catalog', 'главная страница', 'назад', 'back'}


# ── Наименование ─────────────────────────────────────────────────────────────

def extract_name(soup: BeautifulSoup, url: str = '') -> Optional[str]:
    # JSON-LD — только из Product/ItemPage, избегаем Organization/WebSite
    val = _jsonld_typed(soup, 'name', preferred_types=_PRODUCT_TYPES)
    if val and isinstance(val, str) and not _COMPANY_NAME_RE.match(val):
        return val.strip()

    # Microdata itemprop=name — строго фильтруем нетоварные элементы
    for el in soup.find_all(attrs={'itemprop': 'name'}):
        # Пропускаем хлебные крошки
        if el.find_parent(attrs={'class': re.compile(r'breadcrumb|crumb|bread', re.I)}):
            continue
        if el.find_parent(attrs={'itemtype': re.compile(r'BreadcrumbList', re.I)}):
            continue

        text = el.get_text(strip=True)
        if (not text
                or len(text) <= 5
                or text.rstrip().endswith(':')
                or _COMPANY_NAME_RE.match(text)
                or text.lower().strip() in _NAV_WORDS):
            continue

        if el.name in ('h1', 'h2'):
            return text
        elif el.name in ('span', 'div'):
            product_parent = el.find_parent(attrs={'itemtype': re.compile(r'Product|Offer', re.I)})
            if not product_parent:
                continue
            # Пропускаем вложенные свойства: проверяем, нет ли itemprop-предка между el и Product
            has_itemprop_ancestor = False
            for ancestor in el.parents:
                if ancestor == product_parent:
                    break
                if ancestor.get('itemprop'):
                    has_itemprop_ancestor = True
                    break
            if not has_itemprop_ancestor:
                return text

    # H1 — самый надёжный источник названия товара на большинстве сайтов
    # Перебираем все h1 и пропускаем навигационные слова
    for h1 in soup.find_all('h1'):
        text = h1.get_text(strip=True)
        if text and not _COMPANY_NAME_RE.match(text) and text.lower().strip() not in _NAV_WORDS:
            return text

    # H2 — если h1 не нашёл нужного
    for h2 in soup.find_all('h2'):
        text = h2.get_text(strip=True)
        if text and len(text) > 10 and not _COMPANY_NAME_RE.match(text) and text.lower().strip() not in _NAV_WORDS:
            return text

    # Open Graph title
    og = soup.find('meta', property='og:title')
    if og and og.get('content'):
        text = og['content'].strip()
        if text and not _COMPANY_NAME_RE.match(text) and text.lower().strip() not in _NAV_WORDS:
            return text

    # title тега — пробуем вычленить название товара до разделителя «|» или «-»
    title = soup.find('title')
    if title:
        full = title.get_text(strip=True)
        for sep in (' | ', ' - ', ' — ', ' · '):
            if sep in full:
                part = full.split(sep)[0].strip()
                part_l = part.lower()
                if len(part) > 5 and part_l not in _NAV_WORDS and not any(part_l.startswith(w) for w in _NAV_WORDS):
                    return part
        full_l = full.lower().strip()
        if full and full_l not in _NAV_WORDS and not any(full_l.startswith(w) for w in _NAV_WORDS):
            return full

    # Последний резерв: извлечь из URL-slug
    if url:
        path = urlparse(url).path
        m = re.search(r'/(?:product[s]?|catalog|tovar|goods|item|id)/([^/?#]+)', path, re.I)
        if m:
            slug = m.group(1)
            name = re.sub(r'[-_]+', ' ', slug).strip()
            name = re.sub(r'\s+\d{4,}$', '', name).strip()  # убрать хвостовые числа
            if len(name) > 5:
                return name

    return None


# ── Цена ─────────────────────────────────────────────────────────────────────

def extract_price(soup: BeautifulSoup) -> Optional[str]:
    # JSON-LD
    val = _jsonld(soup, 'price')
    if val is not None:
        cleaned = _clean_price(str(val))
        if cleaned:
            return cleaned

    # Microdata
    el = soup.find(attrs={'itemprop': 'price'})
    if el:
        raw = el.get('content') or el.get_text(strip=True)
        cleaned = _clean_price(raw)
        if cleaned:
            return cleaned

    # CSS-паттерны (исключаем "старую цену")
    css_selectors = [
        '[class*="price"]:not([class*="old"]):not([class*="prev"]):not([class*="cross"]):not([class*="base"])',
        '[class*="cost"]:not([class*="old"])',
        '[id*="price"]:not([id*="old"])',
        '[class*="цена"]:not([class*="старая"])',
    ]
    for sel in css_selectors:
        try:
            for el in soup.select(sel)[:5]:
                text = el.get_text(strip=True)
                cleaned = _clean_price(text)
                if cleaned:
                    return cleaned
        except Exception:
            continue

    # Regex по тексту страницы
    text = soup.get_text()
    m = re.search(PRICE_PATTERN, text)
    if m:
        return _clean_price(m.group(1))

    return None


# ── Единица измерения ─────────────────────────────────────────────────────────

def extract_unit(soup: BeautifulSoup) -> Optional[str]:
    # JSON-LD unitText
    val = _jsonld(soup, 'unitText')
    if val:
        return str(val).strip()

    # Microdata
    el = soup.find(attrs={'itemprop': 'unitText'})
    if el:
        return el.get_text(strip=True)

    # Текст рядом с ценой
    price_context = _text_around_price(soup)
    unit = _find_unit_in_text(price_context)
    if unit:
        return unit

    # Паттерн "руб/шт" или "за шт" во всей странице
    text = soup.get_text()
    m = re.search(
        r'(?:руб|₽)[./\s]*\(?\s*(' +
        '|'.join(re.escape(u) for u in UNIT_PATTERNS) +
        r')\s*\)?',
        text, re.IGNORECASE
    )
    if m:
        return m.group(1)

    m = re.search(
        r'(?:за|per)\s+(' +
        '|'.join(re.escape(u) for u in UNIT_PATTERNS) + r')\b',
        text, re.IGNORECASE
    )
    if m:
        return m.group(1)

    return None


# ── Наличие фото ─────────────────────────────────────────────────────────────

def check_has_image(soup: BeautifulSoup) -> bool:
    if _jsonld(soup, 'image'):
        return True

    if soup.find(attrs={'itemprop': 'image'}):
        return True

    containers = soup.select(
        '[class*="product"] img, [class*="gallery"] img, '
        '[class*="photo"] img, [class*="slider"] img'
    )
    if containers:
        return True

    for img in soup.find_all('img'):
        src = img.get('src', '')
        if not src or 'logo' in src.lower() or 'icon' in src.lower():
            continue
        w = img.get('width', '0')
        h = img.get('height', '0')
        try:
            if int(str(w).replace('px', '')) > 80 or int(str(h).replace('px', '')) > 80:
                return True
        except (ValueError, TypeError):
            if any(ext in src.lower() for ext in ['.jpg', '.jpeg', '.png', '.webp']):
                return True

    return False


# ── Утилиты ──────────────────────────────────────────────────────────────────

def _iter_jsonld_items(soup: BeautifulSoup):
    """Итерирует по всем объектам JSON-LD на странице, возвращает (type, dict)."""
    for script in soup.find_all('script', type='application/ld+json'):
        try:
            data = json.loads(script.string or '')
            items = []
            if isinstance(data, list):
                items = [d for d in data if isinstance(d, dict)]
            elif isinstance(data, dict):
                graph = data.get('@graph', [])
                items = [d for d in graph if isinstance(d, dict)] if graph else [data]

            for item in items:
                yield item.get('@type', ''), item

                # Вложенные offers
                offers = item.get('offers', None)
                if isinstance(offers, list) and offers:
                    offers = offers[0]
                if isinstance(offers, dict):
                    yield offers.get('@type', 'Offer'), offers

        except (json.JSONDecodeError, TypeError):
            continue


def _jsonld(soup: BeautifulSoup, field: str):
    """Извлекает поле из любого JSON-LD объекта (без фильтра типа)."""
    for _, item in _iter_jsonld_items(soup):
        if field in item:
            return item[field]
    return None


def _jsonld_typed(soup: BeautifulSoup, field: str, preferred_types: set):
    """
    Извлекает поле из JSON-LD, предпочитая объекты указанных типов.
    Сначала ищет среди preferred_types, затем среди остальных.
    """
    fallback = None
    for item_type, item in _iter_jsonld_items(soup):
        if field not in item:
            continue
        val = item[field]
        if item_type in preferred_types:
            return val  # нашли в нужном типе — сразу возвращаем
        if fallback is None:
            fallback = val  # запомним первый попавшийся
    return fallback


def _clean_price(raw: str) -> Optional[str]:
    """Нормализует строку с ценой до числа."""
    if not raw:
        return None
    s = re.sub(r'[₽\s]', '', raw)
    s = re.sub(r'(?i)руб\.?|rub', '', s)
    s = s.replace(',', '.').strip()
    m = re.search(r'\d[\d.]*', s)
    if m:
        try:
            val = float(m.group())
            if 0 < val < 100_000_000:
                formatted = f'{val:,.2f}'.replace(',', ' ')
                return formatted.rstrip('0').rstrip('.')
        except ValueError:
            pass
    return None


def _text_around_price(soup: BeautifulSoup) -> str:
    """Текст из родительских элементов блока цены."""
    texts = []
    for el in soup.select('[class*="price"], [class*="cost"], [itemprop="price"]')[:3]:
        parent = el.parent or el
        texts.append(parent.get_text(separator=' ', strip=True))
    return ' '.join(texts)


def _find_unit_in_text(text: str) -> Optional[str]:
    if not text:
        return None
    for unit in UNIT_PATTERNS:
        if re.search(r'\b' + re.escape(unit) + r'\b', text, re.IGNORECASE):
            return unit
    return None
