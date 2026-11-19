# task: In the Mystery category, what does 'Sharp Objects' cost?
# start_url: https://books.toscrape.com/
from urllib.parse import urljoin

START_URL = 'https://books.toscrape.com/'

def run(page) -> str:
    page.goto(START_URL)
    page.get_by_role('link', name='Mystery', exact=True).click()
    while True:
        book = page.query_selector('article.product_pod:has(h3 a[title="Sharp Objects"])')
        if book is not None:
            price = book.query_selector('p.price_color')
            if price is not None:
                return price.inner_text().strip()
        next_link = page.query_selector('li.next a')
        if next_link is None:
            return ''
        href = next_link.get_attribute('href')
        if not href:
            return ''
        page.goto(urljoin(page.url, href))

