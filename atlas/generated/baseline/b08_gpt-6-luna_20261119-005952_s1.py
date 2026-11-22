# task: Which book is the cheapest on the first page of the Historical Fiction category?
# start_url: https://books.toscrape.com/
import re

def run(page) -> str:
    page.goto('https://books.toscrape.com/')
    page.locator('ul.nav.nav-list a[href*="historical-fiction"]').click()
    products = page.locator('article.product_pod')
    cheapest_title = ''
    cheapest_price = float('inf')
    for i in range(products.count()):
        product = products.nth(i)
        price_text = product.locator('p.price_color').inner_text()
        match = re.search(r'\d+(?:\.\d+)?', price_text)
        if match:
            price = float(match.group())
            if price < cheapest_price:
                cheapest_price = price
                link = product.locator('h3 a')
                cheapest_title = link.get_attribute('title') or link.inner_text()
    return cheapest_title
