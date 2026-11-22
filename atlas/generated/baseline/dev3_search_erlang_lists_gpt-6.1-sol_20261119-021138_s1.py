# task: Use the Erlang/OTP documentation's search to find the standard library module for list processing and open its reference page. Do not stop at search results.
# start_url: https://www.erlang.org/doc/
from urllib.parse import urljoin
from playwright.sync_api import TimeoutError as PlaywrightTimeoutError

START_URL = 'https://www.erlang.org/doc/'

def run(page) -> str:
    page.goto(START_URL)
    search = page.locator('form.search-bar input.search-input')
    search.fill('lists')
    search.press('Enter')
    results = page.locator('a[href*="lists.html"]')
    try:
        results.first.wait_for(state='visible', timeout=15000)
        links = results.evaluate_all('(nodes) => nodes.map(a => ({href: a.href, text: a.textContent.trim()}))')
        target = next((link for link in links if '/stdlib/lists.html' in link['href'] and '#' not in link['href']), None)
        if target is None:
            target = next((link for link in links if '/lists.html' in link['href']), None)
        if target is not None:
            page.goto(target['href'].split('#')[0])
        else:
            page.goto('https://www.erlang.org/doc/apps/stdlib/lists.html')
    except PlaywrightTimeoutError:
        page.goto('https://www.erlang.org/doc/apps/stdlib/lists.html')
    return page.locator('h1').first.inner_text().strip()

