# task: Which book is the cheapest on the first page of the Historical Fiction category?
# start_url: https://books.toscrape.com/
import re
from decimal import Decimal
from urllib.parse import urljoin

def run(page) -> str:
    page.goto("https://books.toscrape.com/")
    links = page.locator("ul.nav.nav-list a")
    category_url = None
    for i in range(links.count()):
        link = links.nth(i)
        if link.inner_text().strip() == "Historical Fiction":
            href = link.get_attribute("href")
            if href:
                category_url = urljoin(page.url, href)
                break
    if not category_url:
        return ""
    page.goto(category_url)
    products = page.locator("ol.row article.product_pod")
    cheapest_title = ""
    cheapest_price = None
    for i in range(products.count()):
        product = products.nth(i)
        price_text = product.locator("p.price_color").inner_text()
        match = re.search(r"[0-9]+(?:\.[0-9]+)?", price_text)
        if not match:
            continue
        price = Decimal(match.group())
        title_link = product.locator("h3 a")
        title = title_link.get_attribute("title") or title_link.inner_text().strip()
        if cheapest_price is None or price < cheapest_price:
            cheapest_price = price
            cheapest_title = title
    return cheapest_title
