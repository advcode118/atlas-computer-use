# task: What is the total price of all the books in the Science category added together?
# start_url: https://books.toscrape.com/
from decimal import Decimal
from urllib.parse import urljoin
import re

START_URL = 'https://books.toscrape.com/'

def run(page) -> str:
    page.goto(START_URL)
    page.set_default_timeout(15000)
    science = page.locator('ul.nav.nav-list a').filter(has_text=re.compile(r'^\s*Science\s*$')).first
    science.click()
    total = Decimal('0.00')
    while True:
        page.wait_for_selector('article.product_pod p.price_color')
        for price in page.locator('article.product_pod p.price_color').all_text_contents():
            total += Decimal(re.sub(r'[^0-9.]', '', price))
        next_link = page.query_selector('li.next a')
        if next_link is None:
            break
        href = next_link.get_attribute('href')
        if not href:
            break
        page.goto(urljoin(page.url, href))
    return f'£{total:.2f}'
