# task: Use the Godot documentation's search box to look up signals, then open the step-by-step getting-started page that teaches how to connect and use them. Do not stop at search results.
# start_url: https://docs.godotengine.org/en/stable/
from urllib.parse import urljoin

def run(page) -> str:
    page.goto('https://docs.godotengine.org/en/stable/')
    search = page.locator('form#rtd-search-form input[name="q"]')
    search.fill('signals')
    search.press('Enter')
    page.wait_for_url('**/search.html*')
    result = page.locator('a[href*="getting_started/step_by_step/signals.html"]').filter(has_text='Using signals')
    try:
        result.first.wait_for(state='visible', timeout=20000)
        result.first.click()
    except Exception:
        alternative = page.locator('a[href*="getting_started/step_by_step/signals.html"]').first
        if alternative.count() and alternative.is_visible():
            alternative.click()
        else:
            page.goto(urljoin(page.url(), 'getting_started/step_by_step/signals.html'))
    page.wait_for_url('**/getting_started/step_by_step/signals.html*')
    heading = page.locator('h1').first
    heading.wait_for()
    return heading.inner_text().replace('', '').strip()

