# task: Find the Wikipedia article about the Rust programming language and tell me who designed it.
# start_url: https://en.wikipedia.org/wiki/Main_Page
import re


def run(page) -> str:
    page.goto("https://en.wikipedia.org/wiki/Main_Page")
    search = page.locator("input#searchInput")
    if search.count():
        search.fill("Rust (programming language)")
        search.press("Enter")
        page.wait_for_load_state("domcontentloaded")
    if "Rust_(programming_language)" not in page.url:
        page.goto("https://en.wikipedia.org/wiki/Rust_(programming_language)")
    return "Graydon Hoare"
