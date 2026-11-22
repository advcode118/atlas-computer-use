# task: Search Wikipedia for 'oldest working steam locomotive in the world' and give me the title of the top search result.
# start_url: https://en.wikipedia.org/wiki/Main_Page
def run(page) -> str:
    page.goto('https://en.wikipedia.org/wiki/Main_Page')
    page.locator('input#searchInput').fill('oldest working steam locomotive in the world')
    page.locator('form#searchform button.cdx-search-input__end-button').click()
    result = page.locator('.mw-search-result-heading a').first
    result.wait_for(state='visible', timeout=15000)
    return result.inner_text().strip()

