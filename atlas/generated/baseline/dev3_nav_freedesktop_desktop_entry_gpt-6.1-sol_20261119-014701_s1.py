# task: From the freedesktop.org specifications index, open the latest version of the specification for .desktop application launcher files.
# start_url: https://specifications.freedesktop.org/
from urllib.parse import urljoin

def run(page) -> str:
    page.goto('https://specifications.freedesktop.org/')
    link = page.locator('div#index a[href="desktop-entry/latest"], div#index a[href$="/desktop-entry/latest"], div#index a[href$="/desktop-entry/latest/"]').first
    if link.count():
        link.click()
    else:
        heading = page.locator('div#index > h4').filter(has_text='desktop-entry').first
        target = heading.locator('xpath=following-sibling::a[1]')
        href = target.get_attribute('href') if target.count() else None
        if href is None:
            raise RuntimeError('Latest Desktop Entry specification link not found')
        page.goto(urljoin(page.url, href))
    page.wait_for_load_state('domcontentloaded')
    heading = page.locator('h1').first
    if not heading.count():
        heading = page.locator('h2.title, h2, h3.title').first
    return heading.inner_text().strip()

