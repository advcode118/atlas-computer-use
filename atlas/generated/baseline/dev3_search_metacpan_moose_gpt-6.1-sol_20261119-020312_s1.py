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
    if '/pod/' not in page.url:
        link = page.get_by_role('link', name='Moose', exact=True).first
        link.wait_for(state='visible')
        link.click()
        page.wait_for_load_state('domcontentloaded')
    heading = page.locator('h1').first
    heading.wait_for(state='visible')
    return heading.inner_text().strip()

