MARKETPLACE_BLACKLIST = {
    'ozon.ru', 'wildberries.ru', 'avito.ru',
    'market.yandex.ru', 'yandex.ru',
    'sbermegamarket.ru', 'megamarket.ru',
    'aliexpress.ru', 'aliexpress.com',
    'lamoda.ru', 'dns-shop.ru', 'citilink.ru',
    'mvideo.ru', 'eldorado.ru', 'goods.ru',
    'tmall.com', 'joom.com', 'leroymerlin.ru',
    'perekrestok.ru', 'magnit.ru', 'metro-cc.ru',
    'beru.ru', 'sbermarket.ru', 'amazon.com',
    'ebay.com', 'tiu.ru', 'ru.tiu.ru',
    'all.biz', 'youla.ru', 'kupiprodai.ru',
    'vseinstrumenti.ru', 'technopark.ru',
    'regard.ru', 'xcom-shop.ru', '220-volt.ru',
    'kaspi.ru', 'superjob.ru', 'hh.ru',
    'blizko.ru', 'price.ru', 'nadavi.net',
    'market.ru', 'wikimart.ru',
}

# Если на сайте более N ссылок вида /catalog/, /product/ и т.д. — вероятно маркетплейс
MARKETPLACE_PRODUCT_LINK_THRESHOLD = 200

MAX_CONCURRENT_REQUESTS = 5
MAX_SUPPLIERS_PER_PRODUCT = 3
SEARCH_RESULTS_LIMIT = 25
REQUEST_TIMEOUT = 15       # секунды
PLAYWRIGHT_TIMEOUT = 30000  # миллисекунды

RESULTS_DIR = 'результаты'

CONTACTS_PAGE_KEYWORDS = [
    'контакт', 'contact', 'о-компании', 'о_компании', 'about',
    'реквизит', 'о-нас', 'about-us', 'company', 'info',
    'contacts', 'kontakty', 'o-kompanii', 'about-company',
    'kontaktu', 'o-nas', 'rekvizity', 'requisites',
]

# Regex-паттерны для извлечения данных
INN_PATTERN          = r'ИНН(?:/КПП)?[:\s]*(\d{10}|\d{12})'
KPP_COMBINED_PATTERN = r'ИНН/КПП[:\s]*\d{10,12}\s*/\s*(\d{9})'
KPP_PATTERN          = r'КПП[:\s]*(\d{9})'
EMAIL_PATTERN    = r'[a-zA-Z0-9._%+\-]+@[a-zA-Z0-9.\-]+\.[a-zA-Z]{2,}'
PRICE_PATTERN    = r'(\d[\d\s]*(?:[.,]\d{1,2})?)\s*(?:₽|руб\.?|RUB)'

USER_AGENTS = [
    'Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 '
    '(KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36',
    'Mozilla/5.0 (Windows NT 10.0; Win64; x64; rv:121.0) '
    'Gecko/20100101 Firefox/121.0',
    'Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 '
    '(KHTML, like Gecko) Chrome/119.0.0.0 Safari/537.36 Edg/119.0.0.0',
]

UNIT_PATTERNS = [
    'шт', 'штук', 'пара', 'комплект', 'компл', 'набор',
    'кг', 'г', 'т', 'тонн',
    'пог.м', 'пм', 'п.м', 'пог.м.',
    'м²', 'кв.м', 'м2',
    'м³', 'куб.м', 'м3',
    'л', 'литр', 'мл',
    'мм', 'см', 'м',
    'рулон', 'упак', 'уп', 'пачк', 'пачка',
    'мотк', 'моток',
]
