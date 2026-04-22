import asyncio
import logging
from dataclasses import dataclass, field
from typing import Callable, Optional

from playwright.async_api import async_playwright

from config import MAX_CONCURRENT_REQUESTS, MAX_SUPPLIERS_PER_PRODUCT, PLAYWRIGHT_TIMEOUT
from core.search import search_product
from core.scraper import scrape_page
from core.extractor import extract_product_data
from core.supplier import get_supplier_info
from output.excel import save_excel
from output.pdf import save_pdf
from utils.filters import get_domain, is_marketplace_heuristic

logger = logging.getLogger(__name__)


@dataclass
class ProductResult:
    product_name: str
    entries: list = field(default_factory=list)
    warning: Optional[str] = None


@dataclass
class RunConfig:
    product_names: list
    output_dir: str
    progress_callback: Optional[Callable] = None
    log_callback: Optional[Callable] = None
    notify_callback: Optional[Callable] = None


async def run_parser(config: RunConfig):
    """Главный оркестратор парсинга."""
    log      = config.log_callback      or (lambda msg: None)
    progress = config.progress_callback or (lambda v, t: None)
    notify   = config.notify_callback   or (lambda msg, lvl: None)

    all_results: list = []
    trusted_domains: list = []

    total_steps = len(config.product_names) * MAX_SUPPLIERS_PER_PRODUCT
    global_row_counter = [1]

    semaphore = asyncio.Semaphore(MAX_CONCURRENT_REQUESTS)

    async with async_playwright() as pw:
        browser = await pw.chromium.launch(headless=True)
        pw_ctx = await browser.new_context(
            viewport={'width': 1280, 'height': 800},
            locale='ru-RU',
            extra_http_headers={'Accept-Language': 'ru-RU,ru;q=0.9'},
        )

        try:
            for i, product_name in enumerate(config.product_names):
                log(f'[{i + 1}/{len(config.product_names)}] Ищем: «{product_name}»')

                result = await _process_product(
                    product_name=product_name,
                    trusted_domains=trusted_domains if i > 0 else [],
                    pw_ctx=pw_ctx,
                    semaphore=semaphore,
                    output_dir=config.output_dir,
                    global_row_counter=global_row_counter,
                    log=log,
                    progress=progress,
                    step_offset=i * MAX_SUPPLIERS_PER_PRODUCT,
                    total_steps=total_steps,
                )
                all_results.append(result)

                # Доверенные домены обновляем по первому товару
                if i == 0:
                    for entry in result.entries:
                        d = get_domain(entry.get('url') or '')
                        if d and d not in trusted_domains:
                            trusted_domains.append(d)
                    if trusted_domains:
                        log(f'  Доверенные домены: {", ".join(trusted_domains)}')

                # Уведомление если нашли меньше 3 поставщиков
                real_entries = [e for e in result.entries if e.get('url')]
                if len(real_entries) < MAX_SUPPLIERS_PER_PRODUCT:
                    msg = (
                        f'Для «{product_name}» найдено {len(real_entries)} из '
                        f'{MAX_SUPPLIERS_PER_PRODUCT} поставщиков. '
                        'Пустые строки оставлены для ручного заполнения.'
                    )
                    notify(msg, 'warning')
                    log(f'  ⚠ {msg}')

                progress(i * MAX_SUPPLIERS_PER_PRODUCT + MAX_SUPPLIERS_PER_PRODUCT, total_steps)

        finally:
            await pw_ctx.close()
            await browser.close()

    log('Сохраняем результаты в Excel...')
    save_excel(all_results, config.output_dir)
    log('Готово! Файл: результат.xlsx')
    progress(total_steps, total_steps)


# ── Обработка одного товара ───────────────────────────────────────────────────

async def _process_product(
    product_name: str,
    trusted_domains: list,
    pw_ctx,
    semaphore: asyncio.Semaphore,
    output_dir: str,
    global_row_counter: list,
    log: Callable,
    progress: Callable,
    step_offset: int,
    total_steps: int,
) -> ProductResult:

    result = ProductResult(product_name=product_name)
    search_results = await search_product(product_name, trusted_domains=trusted_domains)

    if not search_results:
        log(f'  ✗ Поиск не дал результатов для «{product_name}»')
    else:
        log(f'  Найдено {len(search_results)} кандидатов в поиске')

    seen_domains: set = set()

    for sr in search_results:
        if len([e for e in result.entries if e.get('url')]) >= MAX_SUPPLIERS_PER_PRODUCT:
            break

        url    = sr['url']
        domain = get_domain(url)
        if domain in seen_domains:
            continue
        seen_domains.add(domain)

        log(f'  → {url}')

        async with semaphore:
            entry = await _extract_entry(
                url=url,
                product_name=product_name,
                row_number=global_row_counter[0],
                output_dir=output_dir,
                pw_ctx=pw_ctx,
                log=log,
            )

        if entry:
            result.entries.append(entry)
            global_row_counter[0] += 1
            log(f'  ✓ Поставщик {len(result.entries)}: {domain}')
            progress(step_offset + len(result.entries), total_steps)

    # Пустые строки до MAX_SUPPLIERS_PER_PRODUCT
    filled = len(result.entries)
    for _ in range(MAX_SUPPLIERS_PER_PRODUCT - filled):
        result.entries.append(_empty_entry(product_name, global_row_counter[0]))
        global_row_counter[0] += 1

    return result


# ── Извлечение данных с одной страницы ───────────────────────────────────────

async def _extract_entry(
    url: str,
    product_name: str,
    row_number: int,
    output_dir: str,
    pw_ctx,
    log: Callable,
) -> Optional[dict]:

    try:
        scrape_result = await scrape_page(url, pw_context=pw_ctx)
        if not scrape_result:
            log(f'    ✗ Страница недоступна')
            return None

        soup, screenshot = scrape_result

        if is_marketplace_heuristic(soup, url):
            log(f'    ✗ Похоже на агрегатор — пропускаем')
            return None

        product_data = extract_product_data(soup, url)

        if not product_data.get('price'):
            log(f'    ✗ Цена не найдена')
            return None

        supplier = await get_supplier_info(url)

        if not screenshot:
            screenshot = await _take_screenshot(url, pw_ctx)

        pdf_name = f'{row_number} {product_name}.pdf'
        if screenshot:
            save_pdf(screenshot, output_dir, pdf_name)

        return {
            'row_number':    row_number,
            'product_name':  product_data.get('name') or product_name,
            'unit':          product_data.get('unit'),
            'price':         product_data.get('price'),
            'has_image':     product_data.get('has_image', False),
            'legal_name':    supplier.get('legal_name'),
            'inn':           supplier.get('inn'),
            'kpp':           supplier.get('kpp'),
            'legal_address': supplier.get('legal_address'),
            'website':       supplier.get('website'),
            'email':         supplier.get('email'),
            'url':           url,
            'pdf_file':      pdf_name,
        }

    except Exception as e:
        log(f'    ✗ Ошибка: {e}')
        logger.exception(f'Error extracting {url}')
        return None


async def _take_screenshot(url: str, pw_ctx) -> Optional[bytes]:
    page = None
    try:
        page = await pw_ctx.new_page()
        await page.goto(url, wait_until='domcontentloaded', timeout=PLAYWRIGHT_TIMEOUT)
        await asyncio.sleep(2)
        return await page.screenshot(type='png', full_page=False)
    except Exception as e:
        logger.debug(f'Screenshot failed {url}: {e}')
        return None
    finally:
        if page:
            try:
                await page.close()
            except Exception:
                pass


def _empty_entry(product_name: str, row_number: int) -> dict:
    return {
        'row_number':    row_number,
        'product_name':  product_name,
        'unit':          None,
        'price':         None,
        'has_image':     None,
        'legal_name':    None,
        'inn':           None,
        'kpp':           None,
        'legal_address': None,
        'website':       None,
        'email':         None,
        'url':           None,
        'pdf_file':      None,
    }
