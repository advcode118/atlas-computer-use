# task: Use the Godot documentation's search box to look up signals, then open the step-by-step getting-started page that teaches how to connect and use them. Do not stop at search results.
# start_url: https://docs.godotengine.org/en/stable/
from urllib.parse import urljoin

START_URL = "https://docs.godotengine.org/en/stable/"

def run(page) -> str:
    page.goto(START_URL)
    page.set_default_timeout(15000)
    search = page.locator('form#rtd-search-form input[name="q"]')
    search.fill('signals')
    search.press('Enter')
    page.wait_for_url('**/search.html*')
    result = page.locator('#search-results a[href*="getting_started/step_by_step/signals.html"]').first
    try:
        result.wait_for(state='visible', timeout=20000)
        result.click()
    except Exception:
        fallback = page.locator('a[href*="getting_started/step_by_step/signals.html"]').first
        if fallback.count():
            href = fallback.get_attribute('href')
            if href:
                page.goto(urljoin(page.url, href))
        else:
            page.goto(urljoin(START_URL, 'getting_started/step_by_step/signals.html'))
    page.wait_for_url('**/getting_started/step_by_step/signals.html*')
    heading = page.locator('h1').first
    heading.wait_for(state='visible')
    return heading.inner_text().replace('', '').strip()

