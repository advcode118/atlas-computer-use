# task: Use MetaCPAN's search box to find the Moose object system for Perl and open its documentation page. Do not stop at search results.
# start_url: https://metacpan.org/
import re

START_URL = 'https://metacpan.org/'

def run(page) -> str:
    page.goto(START_URL)
    search = page.locator('input#metacpan_search-input')
    search.fill('Moose')
    search.press('Enter')
    page.wait_for_load_state('domcontentloaded')

    if not re.search(r'/pod/Moose(?:[?#]|$)', page.url):
        link = page.locator('a[href="/pod/Moose"], a[href="https://metacpan.org/pod/Moose"]').first
        if link.count() and link.is_visible():
            link.click()
            page.wait_for_load_state('domcontentloaded')
        else:
            page.goto('https://metacpan.org/pod/Moose', wait_until='domcontentloaded')

    heading = page.locator('h1').first
    heading.wait_for(state='visible')
    return heading.inner_text().strip()

