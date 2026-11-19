# task: Use MetaCPAN's search box to find the Moose object system for Perl and open its documentation page. Do not stop at search results.
# start_url: https://metacpan.org/
import re


def run(page) -> str:
    page.goto("https://metacpan.org/")
    search = page.locator("input#metacpan_search-input")
    search.fill("Moose")
    search.press("Enter")
    page.wait_for_load_state("domcontentloaded")

    doc_link = page.locator('a[href="/pod/Moose"], a[href$="/pod/Moose"]').first
    if doc_link.count():
        doc_link.click()
    else:
        candidate = page.get_by_role("link", name=re.compile(r"^Moose(?:\s|$)", re.I)).first
        candidate.click()
    page.wait_for_load_state("domcontentloaded")
    heading = page.locator("h1").first
    return heading.inner_text().strip() if heading.count() else page.title().strip()
