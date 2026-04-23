import asyncio
import logging

from ddgs import DDGS

from config import SEARCH_RESULTS_LIMIT, MAX_SUPPLIERS_PER_PRODUCT
from utils.filters import get_domain, is_blacklisted, is_russian_site

logger = logging.getLogger(__name__)

# Задержка между запросами для обхода rate-limit DDG
SEARCH_DELAY = 2.5
MAX_NEEDED = MAX_SUPPLIERS_PER_PRODUCT


async def search_product(
    query: str,
    trusted_domains: list = None,
    max_results: int = SEARCH_RESULTS_LIMIT,
) -> list:
    """
    Ищет товар через DuckDuckGo.

    Логика:
    1. Если переданы доверенные домены — ищем в них.
    2. Если результатов меньше 3 — расширяем поиск глобально.

    Возвращает список dict: {url, title, snippet, domain}
    """
    results = []

    # Шаг 1: поиск в доверенных доменах
    if trusted_domains:
        site_operators = ' OR '.join(
            f'site:{d}' for d in trusted_domains[:5]
        )
        domain_query = f'{query} {site_operators}'
        domain_results = await _do_search(domain_query, max_results)

        trusted_set = set(trusted_domains)
        results = [r for r in domain_results if r['domain'] in trusted_set]
        found_domains = {r['domain'] for r in results}
        logger.info(f'По доверенным доменам найдено {len(results)} результатов')

        # Шаг 1b: отдельный запрос для каждого домена, выбитого из общего поиска
        missing = [d for d in trusted_domains[:5] if d not in found_domains]
        for domain in missing:
            targeted = await _do_search(f'{query} site:{domain}', max_results=5)
            for r in targeted:
                if r['domain'] == domain:
                    results.append(r)
                    logger.info(f'Targeted search hit: {domain}')
                    break

    # Шаг 2: глобальный поиск, если мало результатов
    if len(results) < MAX_NEEDED:
        global_query = f'{query} купить цена поставщик'
        global_results = await _do_search(global_query, max_results)
        global_results = [r for r in global_results if _is_valid(r['url'])]

        existing_domains = {r['domain'] for r in results}
        for r in global_results:
            if r['domain'] not in existing_domains:
                results.append(r)
                existing_domains.add(r['domain'])

    return results


async def _do_search(query: str, max_results: int) -> list:
    """Выполняет DDG-запрос в thread executor (DDGS синхронный)."""
    await asyncio.sleep(SEARCH_DELAY)
    raw = []
    try:
        loop = asyncio.get_event_loop()
        raw = await loop.run_in_executor(
            None,
            lambda: list(DDGS().text(query, max_results=max_results))
        )
    except Exception as e:
        logger.warning(f'DDG search error for "{query}": {e}')

    results = []
    for r in raw:
        url = r.get('href', '')
        if url:
            results.append({
                'url': url,
                'title': r.get('title', ''),
                'snippet': r.get('body', ''),
                'domain': get_domain(url),
            })
    return results


def _is_valid(url: str) -> bool:
    return not is_blacklisted(url) and is_russian_site(url)


def extract_domains(search_results: list) -> list:
    """Извлекает уникальные домены из результатов поиска."""
    seen, domains = set(), []
    for r in search_results:
        d = r.get('domain') or get_domain(r.get('url', ''))
        if d and d not in seen:
            seen.add(d)
            domains.append(d)
    return domains
