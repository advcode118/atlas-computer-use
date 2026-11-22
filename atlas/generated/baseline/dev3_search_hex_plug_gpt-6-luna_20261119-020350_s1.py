# task: Use the Hex package search to find the Elixir package named plug and open its package page. Do not stop at search results.
# start_url: https://hex.pm/
import re
import json
from urllib.parse import urlparse


def run(page) -> str:
    page.goto("https://hex.pm/")
    search = page.locator("input#nav-search-input")
    search.fill("plug")
    search.press("Enter")
    package_link = page.locator('a[href="/packages/plug"]').first
    package_link.wait_for(state="visible", timeout=15000)
    package_link.click()
    page.wait_for_url(re.compile(r"https://hex\.pm/packages/plug(?:$|[?#])"), timeout=15000)
    heading = page.locator("h1").first
    heading.wait_for(state="visible", timeout=15000)
    return heading.inner_text().strip()
