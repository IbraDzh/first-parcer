"""
Двухуровневый скрапинг:
  Уровень 1 — urllib (stdlib, sync в executor) — надёжно на всех платформах/Python версиях
  Уровень 2 — Playwright — для JS-сайтов + скриншоты
"""
import asyncio
import logging
import random
import ssl
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from typing import Optional, Tuple

from bs4 import BeautifulSoup

from config import REQUEST_TIMEOUT, PLAYWRIGHT_TIMEOUT, USER_AGENTS

logger = logging.getLogger(__name__)

# Пул потоков для синхронных urllib-вызовов (aiohttp не работает на Win/Python 3.14)
_executor = ThreadPoolExecutor(max_workers=8)

# SSL-контекст без проверки сертификата
_ssl_ctx = ssl.create_default_context()
_ssl_ctx.check_hostname = False
_ssl_ctx.verify_mode = ssl.CERT_NONE


def _fetch_sync(url: str) -> Optional[str]:
    """Синхронный GET через urllib. Запускается в thread executor."""
    try:
        req = urllib.request.Request(
            url,
            headers={
                'User-Agent': random.choice(USER_AGENTS),
                'Accept': 'text/html,application/xhtml+xml;q=0.9,*/*;q=0.8',
                'Accept-Language': 'ru-RU,ru;q=0.9,en;q=0.8',
            }
        )
        with urllib.request.urlopen(req, context=_ssl_ctx, timeout=REQUEST_TIMEOUT) as resp:
            if resp.status != 200:
                return None
            ct = resp.headers.get('Content-Type', '')
            if 'text/html' not in ct:
                return None
            raw = resp.read()
            # Определяем кодировку
            charset = 'utf-8'
            if 'charset=' in ct:
                charset = ct.split('charset=')[-1].strip().split(';')[0].strip()
            return raw.decode(charset, errors='replace')
    except Exception as e:
        logger.debug(f'urllib failed {url}: {type(e).__name__}: {e}')
        return None


def _check_url_sync(url: str) -> bool:
    """Проверяет доступность URL (GET, короткий таймаут)."""
    try:
        req = urllib.request.Request(url, headers={'User-Agent': USER_AGENTS[0]})
        with urllib.request.urlopen(req, context=_ssl_ctx, timeout=8) as resp:
            return resp.status == 200 and 'text/html' in resp.headers.get('Content-Type', '')
    except Exception:
        return False


async def scrape_static(url: str, _session=None) -> Optional[BeautifulSoup]:
    """
    Асинхронная обёртка над urllib (через executor).
    Параметр _session оставлен для совместимости, не используется.
    """
    loop = asyncio.get_event_loop()
    html = await loop.run_in_executor(_executor, _fetch_sync, url)
    if html:
        return BeautifulSoup(html, 'lxml')
    return None


async def check_url(url: str) -> bool:
    """Асинхронная проверка доступности URL."""
    loop = asyncio.get_event_loop()
    return await loop.run_in_executor(_executor, _check_url_sync, url)


async def scrape_dynamic(
    url: str, pw_context
) -> Optional[Tuple[BeautifulSoup, bytes]]:
    """
    Playwright: рендерит страницу, делает скриншот видимой области.
    Возвращает (soup, screenshot_png_bytes).
    """
    page = None
    try:
        page = await pw_context.new_page()
        await page.set_extra_http_headers({'Accept-Language': 'ru-RU,ru;q=0.9'})
        await page.goto(url, wait_until='domcontentloaded', timeout=PLAYWRIGHT_TIMEOUT)
        await asyncio.sleep(2)
        await _scroll_to_product_block(page)

        html = await page.content()
        soup = BeautifulSoup(html, 'lxml')
        screenshot = await page.screenshot(type='png', full_page=False)
        return soup, screenshot

    except Exception as e:
        logger.debug(f'Playwright failed {url}: {e}')
        return None
    finally:
        if page:
            try:
                await page.close()
            except Exception:
                pass


async def _scroll_to_product_block(page):
    """Прокручивает к блоку с ценой / информацией о товаре."""
    for sel in [
        '[class*="price"]', '[itemprop="price"]',
        '[class*="product__price"]', '[class*="product-info"]',
    ]:
        try:
            el = await page.query_selector(sel)
            if el:
                await el.scroll_into_view_if_needed()
                return
        except Exception:
            continue


async def scrape_page(
    url: str,
    session=None,      # сохранён для совместимости сигнатуры
    pw_context=None,
) -> Optional[Tuple[BeautifulSoup, Optional[bytes]]]:
    """
    Двухуровневый скрапинг.
      Уровень 1: urllib/requests (быстро, sync в executor).
      Уровень 2: Playwright (для JS-сайтов).
    Возвращает (soup, screenshot | None).
    """
    soup = await scrape_static(url)
    if soup:
        text = soup.get_text()
        has_price = any(kw in text for kw in ['₽', 'руб', 'цена', 'стоимость', 'price'])
        if has_price:
            logger.debug(f'Static OK: {url}')
            return soup, None

    if pw_context:
        logger.debug(f'Playwright fallback: {url}')
        result = await scrape_dynamic(url, pw_context)
        if result:
            return result

    if soup:
        return soup, None

    return None
