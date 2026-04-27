from urllib.parse import urlparse

from config import MARKETPLACE_BLACKLIST


def get_domain(url: str) -> str:
    """Извлекает корневой домен из URL."""
    try:
        netloc = urlparse(url).netloc.lower()
        if netloc.startswith('www.'):
            netloc = netloc[4:]
        return netloc
    except Exception:
        return ''


def is_blacklisted(url: str) -> bool:
    """Проверяет, входит ли домен в список маркетплейсов."""
    domain = get_domain(url)
    return any(domain == bl or domain.endswith('.' + bl) for bl in MARKETPLACE_BLACKLIST)


def is_russian_site(url: str) -> bool:
    """Проверяет, российский ли сайт (домен .ru или .рф)."""
    domain = get_domain(url)
    return domain.endswith('.ru') or domain.endswith('.рф')



def filter_urls(urls: list) -> list:
    """Отфильтровывает маркетплейсы и нероссийские сайты."""
    return [u for u in urls if not is_blacklisted(u) and is_russian_site(u)]


def deduplicate_by_domain(urls: list, existing_domains: set = None) -> list:
    """Возвращает URL с уникальными доменами, исключая уже виденные."""
    seen = set(existing_domains) if existing_domains else set()
    result = []
    for url in urls:
        domain = get_domain(url)
        if domain and domain not in seen:
            seen.add(domain)
            result.append(url)
    return result
