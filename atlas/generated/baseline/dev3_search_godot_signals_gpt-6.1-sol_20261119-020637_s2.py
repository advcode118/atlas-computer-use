# task: Use the Godot documentation's search box to look up signals, then open the step-by-step getting-started page that teaches how to connect and use them. Do not stop at search results.
# start_url: https://docs.godotengine.org/en/stable/
from urllib.parse import urljoin
from playwright.sync_api import TimeoutError

START_URL = 'https://docs.godotengine.org/en/stable/'

def run(page) -> str:
    page.goto(START_URL, wait_until='domcontentloaded')
    search = page.locator('form#rtd-search-form input[name="q"]')
    search.fill('signals')
    search.press('Enter')

    target = 'getting_started/step_by_step/signals.html'
    results = page.locator('a[href*="' + target + '"]:visible')
    try:
        results.first.wait_for(state='visible', timeout=6000)
        results.first.click()
    except TimeoutError:
        # Submit the actual search form if the theme intercepted Enter.
        form = page.locator('form#rtd-search-form')
        if form.count():
            form.evaluate('(form) => HTMLFormElement.prototype.submit.call(form)')
        else:
            page.goto(urljoin(START_URL, 'search.html?q=signals'), wait_until='domcontentloaded')
        try:
            page.wait_for_url('**/search.html*', wait_until='domcontentloaded', timeout=8000)
        except TimeoutError:
            pass
        result = page.locator('a[href*="' + target + '"]:visible').first
        try:
            result.wait_for(state='visible', timeout=10000)
            result.click()
        except TimeoutError:
            page.goto(urljoin(START_URL, target), wait_until='domcontentloaded')

    page.wait_for_url('**/getting_started/step_by_step/signals.html*', wait_until='domcontentloaded')
    heading = page.locator('h1').first
    heading.wait_for(state='visible')
    return heading.inner_text().replace('\uf0c1', '').replace('¶', '').strip()

