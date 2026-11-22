# task: Search Wikipedia for 'cheese rolling race gloucestershire hill' and tell me the title of the first result on the search results page.
# start_url: https://en.wikipedia.org/wiki/Main_Page
from urllib.parse import quote

START_URL = "https://en.wikipedia.org/wiki/Main_Page"

def run(page) -> str:
    page.goto(START_URL)
    search = page.locator("input#searchInput")
    search.fill("cheese rolling race gloucestershire hill")
    search.press("Enter")
    first_result = page.locator(".mw-search-result-heading a").first
    first_result.wait_for(state="visible", timeout=15000)
    return first_result.inner_text().strip()
