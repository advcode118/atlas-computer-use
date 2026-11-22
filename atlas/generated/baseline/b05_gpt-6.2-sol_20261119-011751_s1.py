# task: How many copies of 'Myriad (Prentor #1)' are in stock? It is in the Fantasy category.
# start_url: https://books.toscrape.com/
import re
from urllib.parse import urljoin


def run(page) -> str:
    page.goto('https://books.toscrape.com/', wait_until='domcontentloaded', timeout=10000)
    fantasy = page.locator('ul.nav.nav-list a').filter(has_text=re.compile(r'^\s*Fantasy\s*$')).first
    if not fantasy.count():
        return ''
    href = fantasy.get_attribute('href')
    seen = set()
    while href:
        url = urljoin(page.url, href)
        if url in seen:
            break
        seen.add(url)
        page.goto(url, wait_until='domcontentloaded', timeout=10000)
        book = page.locator('article.product_pod h3 a[title="Myriad (Prentor #1)"]').first
        if book.count():
            book_href = book.get_attribute('href')
            if not book_href:
                return ''
            page.goto(urljoin(page.url, book_href), wait_until='domcontentloaded', timeout=10000)
            availability = page.locator('table.table-striped tr').filter(has=page.get_by_role('rowheader', name='Availability', exact=True)).locator('td').first
            if not availability.count():
                availability = page.locator('.product_main p.instock.availability').first
            if availability.count():
                match = re.search(r'(\d+)\s+available', availability.inner_text(), re.IGNORECASE)
                if match:
                    return match.group(1)
            return ''
        next_link = page.locator('li.next a').first
        href = next_link.get_attribute('href') if next_link.count() else None
    return ''
