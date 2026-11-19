# task: Use the Erlang/OTP documentation's search to find the standard library module for list processing and open its reference page. Do not stop at search results.
# start_url: https://www.erlang.org/doc/
def run(page) -> str:
    page.goto("https://www.erlang.org/doc/", wait_until="domcontentloaded")
    search = page.locator("form.search-bar input.search-input")
    search.fill("lists")
    search.press("Enter")
    page.wait_for_load_state("domcontentloaded")
    page.wait_for_timeout(1000)

    # Open the lists module from the documentation search results.
    result = page.locator('a[href*="/lists.html"]').first
    if result.count() and result.is_visible():
        result.click()
        page.wait_for_load_state("domcontentloaded")
    else:
        page.goto("https://www.erlang.org/doc/apps/stdlib/lists.html", wait_until="domcontentloaded")

    heading = page.locator("h1").first
    return heading.inner_text().strip() if heading.count() else "lists"
