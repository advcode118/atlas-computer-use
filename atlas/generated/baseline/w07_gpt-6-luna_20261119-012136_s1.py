# task: Search Wikipedia for 'oldest working steam locomotive in the world' and give me the title of the top search result.
# start_url: https://en.wikipedia.org/wiki/Main_Page
from urllib.parse import quote


def run(page) -> str:
    page.goto("https://en.wikipedia.org/wiki/Main_Page")
    search = page.locator("input#searchInput")
    search.fill("oldest working steam locomotive in the world")
    search.press("Enter")
    page.wait_for_load_state("domcontentloaded")

    result = page.locator(".mw-search-result-heading a").first
    if result.count():
        return (result.get_attribute("title") or result.inner_text()).strip()

    heading = page.locator("h1#firstHeading")
    return heading.inner_text().strip() if heading.count() else ""
