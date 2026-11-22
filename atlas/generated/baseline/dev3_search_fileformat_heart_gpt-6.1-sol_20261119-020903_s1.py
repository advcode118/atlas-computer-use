# task: Use FileFormat.Info's Unicode character search to find the playing-card heart symbol (the suit, not the heavy heart) and open its character page. Do not stop at search results.
# start_url: https://www.fileformat.info/info/unicode/char/search.htm
import re

START_URL = 'https://www.fileformat.info/info/unicode/char/search.htm'

def run(page) -> str:
    page.goto(START_URL)
    page.set_default_timeout(10000)
    consent = page.locator('button.fc-cta-consent')
    if consent.count() and consent.first.is_visible():
        consent.first.click()
    form = page.locator('form.form-horizontal')
    form.locator('input[name="q"]').fill('heart suit')
    form.locator('input[type="submit"]').click()
    target = page.get_by_role('link', name=re.compile(r'^BLACK HEART SUIT$', re.I))
    if not target.count():
        target = page.locator('a[href*="/2665/"]')
    if not target.count():
        target = page.locator('a[href*="/2665/"] , a[href*="/2665/index.htm"]')
    target.first.click()
    heading = page.locator('h1').filter(has_not=page.locator('.fc-dialog-headline')).first
    return heading.inner_text().strip()

