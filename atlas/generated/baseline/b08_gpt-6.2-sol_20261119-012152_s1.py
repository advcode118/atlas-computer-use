# task: Which book is the cheapest on the first page of the Historical Fiction category?
# start_url: https://books.toscrape.com/
from decimal import Decimal


def run(page) -> str:
    page.goto('https://books.toscrape.com/')
    page.locator('ul.nav.nav-list').get_by_role('link', name='Historical Fiction', exact=True).click()
    books = page.locator('ol.row > li article.product_pod')
    books.first.wait_for(state='visible')
    cheapest_title = ''
    cheapest_price = None
    for book in books.all():
        title_link = book.locator('h3 a')
        title = title_link.get_attribute('title') or title_link.inner_text().strip()
        price_text = book.locator('p.price_color').inner_text().strip()
        price = Decimal(price_text.replace('£', '').replace(',', ''))
        if cheapest_price is None or price < cheapest_price:
            cheapest_title = title
            cheapest_price = price
    return cheapest_title
