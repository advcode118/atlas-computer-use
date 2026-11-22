# task: Search Wikipedia for 'cheese rolling race gloucestershire hill' and tell me the title of the first result on the search results page.
# start_url: https://en.wikipedia.org/wiki/Main_Page
def run(page) -> str:
    page.goto('https://en.wikipedia.org/wiki/Main_Page')
    page.locator('input#searchInput').fill('cheese rolling race gloucestershire hill')
    page.locator('form#searchform button.cdx-search-input__end-button').click()
    result = page.locator('.mw-search-results .mw-search-result-heading a').first
    result.wait_for(state='visible', timeout=15000)
    return result.inner_text().strip()

