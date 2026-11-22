# task: Search Wikipedia for 'oldest working steam locomotive in the world' and give me the title of the top search result.
# start_url: https://en.wikipedia.org/wiki/Main_Page
def run(page) -> str:
    page.goto('https://en.wikipedia.org/wiki/Main_Page', wait_until='domcontentloaded', timeout=18000)
    search = page.locator('form#searchform input#searchInput')
    search.fill('oldest working steam locomotive in the world', timeout=8000)
    page.locator('form#searchform button.cdx-search-input__end-button').click(timeout=8000)
    result = page.locator('.mw-search-results .mw-search-result-heading a').first
    result.wait_for(state='visible', timeout=15000)
    return result.inner_text(timeout=5000).strip()

