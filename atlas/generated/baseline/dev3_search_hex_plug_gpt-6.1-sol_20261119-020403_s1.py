# task: Use the Hex package search to find the Elixir package named plug and open its package page. Do not stop at search results.
# start_url: https://hex.pm/
def run(page) -> str:
    page.goto('https://hex.pm/')
    search = page.locator('input#nav-search-input')
    search.fill('plug')
    search.press('Enter')
    link = page.locator('a[href="/packages/plug"]').first
    link.wait_for(state='visible')
    link.click()
    page.wait_for_url('https://hex.pm/packages/plug')
    heading = page.locator('h1').first
    heading.wait_for(state='visible')
    return heading.inner_text().strip()

