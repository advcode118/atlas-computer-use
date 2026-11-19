# task: Use the Hex package search to find the Elixir package named plug and open its package page. Do not stop at search results.
# start_url: https://hex.pm/
def run(page) -> str:
    page.goto("https://hex.pm/")
    search = page.locator("input#nav-search-input")
    search.fill("plug")
    search.press("Enter")
    page.wait_for_load_state("domcontentloaded")
    package_link = page.locator('a[href="/packages/plug"]').first
    package_link.wait_for(state="visible", timeout=15000)
    package_link.click()
    page.wait_for_load_state("domcontentloaded")
    heading = page.locator("h1").first
    heading.wait_for(state="visible", timeout=15000)
    return heading.inner_text().strip()
