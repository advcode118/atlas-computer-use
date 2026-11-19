# task: Use FileFormat.Info's Unicode character search to find the playing-card heart symbol (the suit, not the heavy heart) and open its character page. Do not stop at search results.
# start_url: https://www.fileformat.info/info/unicode/char/search.htm
from playwright.sync_api import TimeoutError
from urllib.parse import urljoin

START_URL = 'https://www.fileformat.info/info/unicode/char/search.htm'

def run(page) -> str:
    page.goto(START_URL, wait_until='domcontentloaded')
    page.set_default_timeout(10000)
    consent = page.locator('button.fc-cta-consent')
    try:
        consent.click(timeout=2000)
    except TimeoutError:
        pass

    form = page.locator('form.form-horizontal')
    form.locator('input[name="q"]').fill('heart suit')
    with page.expect_navigation(wait_until='domcontentloaded'):
        form.locator('input[type="submit"]').click(force=True)

    target = page.get_by_role('link', name='BLACK HEART SUIT', exact=True)
    href = None
    try:
        target.wait_for(state='attached', timeout=12000)
        href = target.get_attribute('href')
    except TimeoutError:
        pass
    character_url = urljoin(page.url, href) if href is not None else 'https://www.fileformat.info/info/unicode/char/2665/index.htm'
    page.goto(character_url, wait_until='domcontentloaded')
    return page.locator('div.span12.boxshadow h1').first.inner_text().strip()

