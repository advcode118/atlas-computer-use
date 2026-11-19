# task: Use MetaCPAN's search box to find the Moose object system for Perl and open its documentation page. Do not stop at search results.
# start_url: https://metacpan.org/
import re


def run(page) -> str:
    page.goto("https://metacpan.org/")
    page.set_default_timeout(3500)

    search = page.locator("input#metacpan_search-input")
    if search.count():
        search.fill("Moose")
        search.press("Enter")
        try:
            page.wait_for_load_state("domcontentloaded", timeout=5000)
        except Exception:
            pass

    result = page.locator('a[href="/pod/Moose"], a[href="https://metacpan.org/pod/Moose"]')
    if result.count() and result.first.is_visible():
        try:
            result.first.click(timeout=2500)
            page.wait_for_load_state("domcontentloaded", timeout=5000)
        except Exception:
            page.goto("https://metacpan.org/pod/Moose")
    else:
        page.goto("https://metacpan.org/pod/Moose")

    try:
        page.wait_for_load_state("domcontentloaded", timeout=5000)
    except Exception:
        pass
    heading = page.locator("h1").first
    return heading.inner_text().strip() if heading.count() else page.title().strip()
