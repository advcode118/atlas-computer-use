# task: How many copies of 'Myriad (Prentor #1)' are in stock? It is in the Fantasy category.
# start_url: https://books.toscrape.com/
import re
from urllib.parse import urljoin

START_URL = 'https://books.toscrape.com/'

def run(page) -> str:
    page.goto(START_URL)
    category = page.get_by_role('link', name='Fantasy', exact=True)
    category.click()
    while True:
        book = page.query_selector('article.product_pod h3 a[title="Myriad (Prentor #1)"]')
        if book is not None:
            href = book.get_attribute('href')
            if href:
                page.goto(urljoin(page.url, href))
                availability = page.query_selector('.product_main .availability')
                if availability is not None:
                    match = re.search(r'(\d+)\s+available', availability.inner_text())
                    if match:
                        return match.group(1)
                row = page.locator('tr').filter(has=page.get_by_role('cell', name='Availability', exact=True))
                match = re.search(r'(\d+)\s+available', row.inner_text())
                return match.group(1) if match else ''
        next_link = page.query_selector('li.next a')
        if next_link is None:
            return ''
        href = next_link.get_attribute('href')
        if not href:
            return ''
        page.goto(urljoin(page.url, href))
