# task: From the freedesktop.org specifications index, open the latest version of the specification for .desktop application launcher files.
# start_url: https://specifications.freedesktop.org/
from urllib.parse import urljoin

def run(page) -> str:
    page.goto('https://specifications.freedesktop.org/')
    link = page.locator('div#index a[href="desktop-entry/latest"], div#index a[href="https://specifications.freedesktop.org/desktop-entry/latest" ]').first
    href = link.get_attribute('href')
    if href is None:
        raise ValueError('Specification link has no URL')
    page.goto(urljoin(page.url, href))
    heading = page.locator('h1').first
    if heading.count() == 0:
        heading = page.locator('h2.title, h2, h3.title').first
    return heading.inner_text().strip()

