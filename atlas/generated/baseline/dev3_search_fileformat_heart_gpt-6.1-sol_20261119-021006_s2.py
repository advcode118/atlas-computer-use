# task: Use FileFormat.Info's Unicode character search to find the playing-card heart symbol (the suit, not the heavy heart) and open its character page. Do not stop at search results.
# start_url: https://www.fileformat.info/info/unicode/char/search.htm
from playwright.sync_api import TimeoutError
from urllib.parse import urljoin

START_URL = 'https://www.fileformat.info/info/unicode/char/search.htm'

def run(page) -> str:
    page.goto(START_URL)
    page.set_default_timeout(15000)
    consent = page.locator('button.fc-cta-consent')
    try:
        consent.wait_for(state='visible', timeout=2500)
        consent.click()
    except TimeoutError:
        pass
    form = page.locator('form.form-horizontal')
    form.locator('input[name="q"]').fill('heart suit')
    with page.expect_navigation(wait_until='domcontentloaded'):
        form.locator('input[type="submit"]').click(force=True)
    target = page.locator('a[href*="/2665/"]').first
    target.wait_for(state='attached')
    href = target.get_attribute('href')
    if href is not None:
        page.goto(urljoin(page.url, href), wait_until='domcontentloaded')
    return page.locator('div.span12.boxshadow h1').first.inner_text().strip()

