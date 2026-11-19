# task: Use MetaCPAN's search box to find the Moose object system for Perl and open its documentation page. Do not stop at search results.
# start_url: https://metacpan.org/
import re

def run(page) -> str:
    page.goto('https://metacpan.org/')
    search = page.locator('input#metacpan_search-input')
    search.fill('Moose')
    search.press('Enter')
    page.wait_for_load_state('domcontentloaded')
    link = page.get_by_role('link', name='Moose', exact=True).filter(has_not=page.locator('img')).first
    link.wait_for(state='visible')
    link.click()
    page.wait_for_load_state('domcontentloaded')
    heading = page.locator('h1').first
    heading.wait_for(state='visible')
    return heading.inner_text().strip()

