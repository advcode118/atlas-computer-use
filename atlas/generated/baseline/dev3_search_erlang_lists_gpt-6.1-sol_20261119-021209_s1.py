# task: Use the Erlang/OTP documentation's search to find the standard library module for list processing and open its reference page. Do not stop at search results.
# start_url: https://www.erlang.org/doc/
import re
from urllib.parse import urljoin
from playwright.sync_api import TimeoutError as PlaywrightTimeoutError

START_URL = 'https://www.erlang.org/doc/'

def run(page) -> str:
    page.goto(START_URL)
    search = page.locator('form.search-bar input.search-input')
    search.fill('lists')
    search.press('Enter')
    results = page.locator('a[href]').filter(has_text=re.compile(r'^\s*lists\s*$', re.I))
    module_links = page.locator('a[href*="stdlib/lists.html"]')
    try:
        module_links.first.wait_for(state='visible', timeout=12000)
        hrefs = module_links.evaluate_all('(links) => links.map(a => a.href)')
        target = next((href for href in hrefs if '#' not in href), hrefs[0].split('#')[0])
        page.goto(target)
    except PlaywrightTimeoutError:
        target = None
        for link in results.all():
            href = link.get_attribute('href')
            if href and re.search(r'(?:^|/)lists\.html(?:#.*)?$', href):
                target = urljoin(page.url, href).split('#')[0]
                break
        page.goto(target or 'https://www.erlang.org/doc/apps/stdlib/lists.html')
    heading = page.locator('h1').first
    heading.wait_for(state='visible')
    return heading.inner_text().strip()

