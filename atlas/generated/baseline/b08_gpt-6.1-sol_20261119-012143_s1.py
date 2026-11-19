# task: Which book is the cheapest on the first page of the Historical Fiction category?
# start_url: https://books.toscrape.com/
import re
from decimal import Decimal

START_URL = 'https://books.toscrape.com/'

def run(page) -> str:
    page.goto(START_URL)
    page.get_by_role('link', name='Historical Fiction', exact=True).click()
    page.wait_for_selector('article.product_pod h3 a')
    cheapest_title = ''
    cheapest_price = None
    for product in page.query_selector_all('article.product_pod'):
        link = product.query_selector('h3 a')
        price_element = product.query_selector('p.price_color')
        if link is None or price_element is None:
            continue
        match = re.search(r'\d+(?:\.\d+)?', price_element.inner_text())
        if match is None:
            continue
        price = Decimal(match.group())
        if cheapest_price is None or price < cheapest_price:
            cheapest_price = price
            cheapest_title = link.get_attribute('title') or link.inner_text().strip()
    return cheapest_title

