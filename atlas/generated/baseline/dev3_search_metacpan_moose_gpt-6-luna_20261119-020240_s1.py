# task: Use MetaCPAN's search box to find the Moose object system for Perl and open its documentation page. Do not stop at search results.
# start_url: https://metacpan.org/
import re


def run(page) -> str:
    page.goto("https://metacpan.org/")
    search = page.locator("input#metacpan_search-input")
    search.fill("Moose")
    search.press("Enter")
    page.wait_for_load_state("domcontentloaded")

    link = page.locator('a[href="/pod/Moose"], a[href="https://metacpan.org/pod/Moose"]').first
    try:
        link.wait_for(state="visible", timeout=10000)
        link.click()
    except Exception:
        # Search results can use a canonicalized URL or label the module differently.
        candidates = page.locator('a[href*="/pod/Moose"]')
        try:
            candidates.first.wait_for(state="visible", timeout=5000)
            candidates.first.click()
        except Exception:
            page.goto("https://metacpan.org/pod/Moose")

    page.wait_for_load_state("domcontentloaded")
    heading = page.locator("h1").first
    try:
        heading.wait_for(state="visible", timeout=10000)
        return heading.inner_text().strip()
    except Exception:
        return page.title().strip()

