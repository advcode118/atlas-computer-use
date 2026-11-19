# task: Search Wikipedia for 'oldest working steam locomotive in the world' and give me the title of the top search result.
# start_url: https://en.wikipedia.org/wiki/Main_Page
from urllib.parse import urlencode


def run(page) -> str:
    page.goto('https://en.wikipedia.org/wiki/Main_Page', timeout=15000)
    params = urlencode({'title': 'Special:Search', 'search': 'oldest working steam locomotive in the world', 'fulltext': '1'})
    page.goto('https://en.wikipedia.org/w/index.php?' + params, timeout=15000)
    result = page.locator('.mw-search-results .mw-search-result-heading a').first
    return result.inner_text(timeout=15000).strip()

