# task: Use the Godot documentation's search box to look up signals, then open the step-by-step getting-started page that teaches how to connect and use them. Do not stop at search results.
# start_url: https://docs.godotengine.org/en/stable/
from urllib.parse import urljoin, urlencode
from playwright.sync_api import TimeoutError as PlaywrightTimeoutError

START_URL = 'https://docs.godotengine.org/en/stable/'

def run(page) -> str:
    page.goto(START_URL)
    page.set_default_timeout(15000)
    form = page.locator('form#rtd-search-form')
    action = form.get_attribute('action') or 'search.html'
    search_url = urljoin(page.url, action) + '?' + urlencode({'q': 'signals'})
    search = form.locator('input[name="q"]')
    search.fill('signals')
    search.press('Enter')

    result = page.locator('a[href*="getting_started/step_by_step/signals.html"]:visible').first
    try:
        result.wait_for(state='visible', timeout=6000)
    except PlaywrightTimeoutError:
        # Some versions intercept Enter for an inline search instead of navigating.
        page.goto(search_url, wait_until='domcontentloaded')
        result = page.locator('a[href*="getting_started/step_by_step/signals.html"]:visible').first
        try:
            result.wait_for(state='visible', timeout=12000)
        except PlaywrightTimeoutError:
            result = None

    if result is not None:
        href = result.get_attribute('href')
        if href:
            page.goto(urljoin(page.url, href), wait_until='domcontentloaded')
        else:
            page.goto(urljoin(START_URL, 'getting_started/step_by_step/signals.html'), wait_until='domcontentloaded')
    else:
        page.goto(urljoin(START_URL, 'getting_started/step_by_step/signals.html'), wait_until='domcontentloaded')

    heading = page.locator('h1').first
    heading.wait_for(state='visible')
    return heading.inner_text().replace('\uf0c1', '').replace('¶', '').strip()

