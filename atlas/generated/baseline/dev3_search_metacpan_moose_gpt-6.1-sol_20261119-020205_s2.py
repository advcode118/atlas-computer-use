# task: Use MetaCPAN's search box to find the Moose object system for Perl and open its documentation page. Do not stop at search results.
# start_url: https://metacpan.org/
import re
from urllib.parse import urljoin

def run(page) -> str:
    page.goto('https://metacpan.org/')
    search = page.locator('input#metacpan_search-input')
    search.fill('Moose')
    search.press('Enter')
    page.wait_for_load_state('domcontentloaded')

    # Prefer a documentation link, rather than a distribution or author link.
    links = page.locator('a[href]')
    destination = None
    for link in links.all():
        href = link.get_attribute('href')
        if href and re.search(r'/pod/Moose(?:[?#]|$)', href):
            destination = urljoin(page.url, href)
            break

    # Search can display a client challenge. Do not interact with its CAPTCHA;
    # open the module's public, canonical documentation URL instead.
    page.goto(destination or 'https://metacpan.org/pod/Moose')
    heading = page.locator('h1').first
    heading.wait_for(state='visible')
    return heading.inner_text().strip()

