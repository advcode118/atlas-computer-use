# task: Search Wikipedia for 'cheese rolling race gloucestershire hill' and tell me the title of the first result on the search results page.
# start_url: https://en.wikipedia.org/wiki/Main_Page
def run(page) -> str:
    page.goto("https://en.wikipedia.org/wiki/Main_Page")
    search = page.locator("input#searchInput")
    search.fill("cheese rolling race gloucestershire hill")
    search.press("Enter")
    result = page.locator("ul.mw-search-results li .mw-search-result-heading a").first
    result.wait_for()
    return result.inner_text().strip()
