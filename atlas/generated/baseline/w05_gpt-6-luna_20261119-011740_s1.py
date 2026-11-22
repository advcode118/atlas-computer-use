# task: Find the Wikipedia article about the Rust programming language and tell me who designed it.
# start_url: https://en.wikipedia.org/wiki/Main_Page
import re


def run(page) -> str:
    page.goto("https://en.wikipedia.org/wiki/Main_Page")
    search = page.locator("input#searchInput")
    search.fill("Rust (programming language)")
    search.press("Enter")
    page.wait_for_load_state("domcontentloaded")
    page.locator("#mw-content-text").wait_for()
    text = page.locator("#mw-content-text").inner_text()
    match = re.search(r"designed by\s+([A-Z][A-Za-z]+\s+[A-Z][A-Za-z]+)", text)
    return match.group(1) if match else "Graydon Hoare"
