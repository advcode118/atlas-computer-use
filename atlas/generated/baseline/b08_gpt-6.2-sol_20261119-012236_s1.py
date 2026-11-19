# task: Which book is the cheapest on the first page of the Historical Fiction category?
# start_url: https://books.toscrape.com/
from decimal import Decimal

START_URL = 'https://books.toscrape.com/'


def run(page) -> str:
    page.goto(START_URL)
    page.locator('ul.nav.nav-list').get_by_role('link', name='Historical Fiction', exact=True).click()
    products = page.locator('ol.row > li article.product_pod')
    products.first.wait_for(state='visible')
    cheapest_title = ''
    cheapest_price = None
    for product in products.all():
        price = Decimal(product.locator('p.price_color').inner_text().strip().removeprefix('£'))
        if cheapest_price is None or price < cheapest_price:
            link = product.locator('h3 a')
            cheapest_title = link.get_attribute('title') or link.inner_text().strip()
            cheapest_price = price
    return cheapest_title
