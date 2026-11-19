# task: From the Express.js home page, open the guide page that explains how to use middleware in an Express app.
# start_url: https://expressjs.com/
from urllib.parse import urljoin

def run(page) -> str:
    page.goto('https://expressjs.com/')
    link = page.locator('a[href*="/guide/using-middleware"]').first
    href = link.get_attribute('href')
    if href is None:
        raise ValueError('Middleware guide link has no destination')
    page.goto(urljoin(page.url, href))
    return page.locator('h1').first.inner_text().strip()

