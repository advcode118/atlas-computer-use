# task: How many copies of 'Myriad (Prentor #1)' are in stock? It is in the Fantasy category.
# start_url: https://books.toscrape.com/
import re


def run(page) -> str:
    page.goto('https://books.toscrape.com/', timeout=15000)
    page.locator('ul.nav.nav-list').get_by_role('link', name='Fantasy', exact=True).click(timeout=10000)
    while True:
        book = page.query_selector('article.product_pod h3 a[title="Myriad (Prentor #1)"]')
        if book is not None:
            book.click(timeout=10000)
            availability = page.query_selector('div.product_main p.instock.availability')
            if availability is None:
                return ''
            match = re.search(r'\((\d+)\s+available\)', availability.inner_text(), re.IGNORECASE)
            return match.group(1) if match else ''
        next_link = page.query_selector('li.next a')
        if next_link is None:
            return ''
        next_link.click(timeout=10000)

