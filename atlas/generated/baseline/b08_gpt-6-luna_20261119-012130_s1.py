# task: Which book is the cheapest on the first page of the Historical Fiction category?
# start_url: https://books.toscrape.com/
import re
from urllib.parse import urljoin


def run(page) -> str:
    page.goto("https://books.toscrape.com/")
    category = page.locator('ul.nav.nav-list a[href*="historical-fiction_"]')
    if category.count() == 0:
        return ""
    href = category.first.get_attribute("href")
    if not href:
        return ""
    page.goto(urljoin(page.url, href))
    products = page.locator("ol.row article.product_pod")
    cheapest_title = ""
    cheapest_price = float("inf")
    for i in range(products.count()):
        product = products.nth(i)
        price_text = product.locator("p.price_color").inner_text()
        match = re.search(r"\d+(?:\.\d+)?", price_text)
        if not match:
            continue
        price = float(match.group())
        title_link = product.locator("h3 a")
        title = title_link.get_attribute("title") or title_link.inner_text()
        if price < cheapest_price:
            cheapest_price = price
            cheapest_title = title.strip()
    return cheapest_title
