# task: Use the Hex package search to find the Elixir package named plug and open its package page. Do not stop at search results.
# start_url: https://hex.pm/
def run(page) -> str:
    page.goto('https://hex.pm/')
    search = page.locator('#nav-search-input')
    search.fill('plug')
    search.press('Enter')
    page.wait_for_url('**/packages?**')
    page.locator('a[href="/packages/plug"]').first.click()
    page.wait_for_url('**/packages/plug')
    heading = page.locator('main h1').first
    if heading.count() == 0:
        heading = page.locator('h1').first
    return heading.inner_text().strip()

