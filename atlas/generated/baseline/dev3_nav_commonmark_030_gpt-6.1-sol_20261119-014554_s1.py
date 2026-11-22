# task: From the CommonMark home page, open the version of the CommonMark specification that was published in June 2021.
# start_url: https://commonmark.org/
import re

START_URL = 'https://commonmark.org/'

def run(page) -> str:
    page.goto(START_URL)
    page.get_by_role('link', name='spec.commonmark.org', exact=True).click()
    rows = page.locator('tr').filter(has_text=re.compile(r'2021-06|June\s+\d+,?\s+2021|\d+\s+June\s+2021', re.I))
    if rows.count():
        link = rows.first.locator('a').filter(has_text=re.compile(r'0\.30|spec', re.I))
        if link.count():
            link.first.click()
        else:
            rows.first.locator('a').first.click()
    else:
        page.get_by_role('link', name=re.compile(r'^(?:Version\s+)?0\.30$')).first.click()
    return page.locator('h1').first.inner_text().strip()

