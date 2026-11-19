# task: Search Wikipedia for 'oldest working steam locomotive in the world' and give me the title of the top search result.
# start_url: https://en.wikipedia.org/wiki/Main_Page
from urllib.parse import quote


def run(page) -> str:
    page.goto("https://en.wikipedia.org/wiki/Main_Page")
    search = page.locator("input#searchInput")
    if search.count() == 0:
        return ""
    search.fill("oldest working steam locomotive in the world")
    search.press("Enter")
    result = page.locator("#mw-content-text .mw-search-result-heading a").first
    result.wait_for(state="visible", timeout=15000)
    return result.inner_text().strip()
