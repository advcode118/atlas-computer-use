# task: From the CommonMark home page, open the version of the CommonMark specification that was published in June 2021.
# start_url: https://commonmark.org/
import re


def run(page) -> str:
    page.goto('https://commonmark.org/')
    page.get_by_role('link', name='spec.commonmark.org', exact=True).click()
    version = page.locator('a').filter(has_text=re.compile(r'\b0\.30\b')).first
    if version.count() == 0:
        version = page.locator('a[href="/0.30/"], a[href="0.30/"], a[href="https://spec.commonmark.org/0.30/"]').first
    version.click()
    heading = page.locator('h1').first
    heading.wait_for(state='visible')
    return heading.inner_text().strip()

