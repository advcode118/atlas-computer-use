# task: Search Wikipedia for 'cheese rolling race gloucestershire hill' and tell me the title of the first result on the search results page.
# start_url: https://en.wikipedia.org/wiki/Main_Page
from urllib.parse import urlencode


def run(page) -> str:
    page.goto('https://en.wikipedia.org/wiki/Main_Page', timeout=20000, wait_until='domcontentloaded')
    query = urlencode({'title': 'Special:Search', 'search': 'cheese rolling race gloucestershire hill', 'fulltext': '1'})
    page.goto('https://en.wikipedia.org/w/index.php?' + query, timeout=20000, wait_until='domcontentloaded')
    first_result = page.locator('.mw-search-results .mw-search-result-heading a').first
    return first_result.inner_text(timeout=15000).strip()

