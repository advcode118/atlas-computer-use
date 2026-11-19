# task: Search Wikipedia for 'oldest working steam locomotive in the world' and give me the title of the top search result.
# start_url: https://en.wikipedia.org/wiki/Main_Page
from urllib.parse import urlencode

def run(page) -> str:
    page.goto('https://en.wikipedia.org/wiki/Main_Page')
    query = 'oldest working steam locomotive in the world'
    page.goto('https://en.wikipedia.org/w/index.php?' + urlencode({'title': 'Special:Search', 'search': query, 'fulltext': '1'}))
    result = page.locator('.mw-search-results .mw-search-result-heading a').first
    result.wait_for(state='visible', timeout=15000)
    return result.inner_text().strip()

