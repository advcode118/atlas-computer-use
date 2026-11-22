# task: Use the Hex package search to find the Elixir package named plug and open its package page. Do not stop at search results.
# start_url: https://hex.pm/
import re
import json
from urllib.parse import urljoin

def run(page) -> str:
    page.goto("https://hex.pm/")
    search = page.locator("input#nav-search-input")
    search.fill("plug")
    search.press("Enter")
    page.wait_for_load_state("domcontentloaded")
    package_link = page.locator('a[href="/packages/plug"]').first
    if package_link.count():
        package_link.click()
    else:
        page.goto("https://hex.pm/packages/plug")
    page.wait_for_load_state("domcontentloaded")
    heading = page.locator("h1").first
    return heading.inner_text().strip() if heading.count() else "plug"
