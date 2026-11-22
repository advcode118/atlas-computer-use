# task: Use FileFormat.Info's Unicode character search to find the playing-card heart symbol (the suit, not the heavy heart) and open its character page. Do not stop at search results.
# start_url: https://www.fileformat.info/info/unicode/char/search.htm
from playwright.sync_api import TimeoutError

START_URL = 'https://www.fileformat.info/info/unicode/char/search.htm'


def dismiss_consent(page):
    button = page.locator('button.fc-cta-consent').first
    try:
        button.wait_for(state='visible', timeout=2500)
        button.click()
        button.wait_for(state='hidden', timeout=5000)
    except TimeoutError:
        pass


def run(page) -> str:
    page.goto(START_URL)
    page.set_default_timeout(15000)
    dismiss_consent(page)
    form = page.locator('form.form-horizontal')
    form.locator('input[name="q"]').fill('heart suit')
    form.locator('input[type="submit"]').click()
    page.wait_for_url('**/search.htm?q=heart+suit')
    target = page.get_by_role('link', name='BLACK HEART SUIT', exact=True)
    target.wait_for(state='attached')
    dismiss_consent(page)
    target.click()
    page.wait_for_url('**/2665/**')
    heading = page.locator('div.span12.boxshadow h1').first
    heading.wait_for(state='visible')
    return heading.inner_text().strip()

