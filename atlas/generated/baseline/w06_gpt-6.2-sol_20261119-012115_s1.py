# task: Search Wikipedia for 'cheese rolling race gloucestershire hill' and tell me the title of the first result on the search results page.
# start_url: https://en.wikipedia.org/wiki/Main_Page
from urllib.parse import urlencode


def run(page) -> str:
    page.goto('https://en.wikipedia.org/wiki/Main_Page', wait_until='domcontentloaded', timeout=15000)
    query = 'cheese rolling race gloucestershire hill'
    params = urlencode({'title': 'Special:Search', 'search': query, 'fulltext': '1'})
    page.goto('https://en.wikipedia.org/w/index.php?' + params, wait_until='domcontentloaded', timeout=15000)
    first_title = page.locator('.mw-search-results .mw-search-result-heading a').first
    return first_title.inner_text(timeout=15000).strip()

