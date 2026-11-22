# task: Which book is the cheapest on the first page of the Historical Fiction category?
# start_url: https://books.toscrape.com/
import re
from urllib.parse import urljoin

def run(page) -> str:
    page.goto("https://books.toscrape.com/")
    category = page.locator("ul.nav.nav-list a", has_text="Historical Fiction")
    href = category.get_attribute("href") if category.count() else None
    if not href:
        return ""
    page.goto(urljoin(page.url, href))
    books = page.locator("ol.row article.product_pod")
    cheapest_title = ""
    cheapest_price = float("inf")
    for i in range(books.count()):
        book = books.nth(i)
        price_text = book.locator("p.price_color").inner_text()
        match = re.search(r"[0-9]+(?:\.[0-9]+)?", price_text)
        if not match:
            continue
        price = float(match.group())
        title_link = book.locator("h3 a")
        title = title_link.get_attribute("title") or title_link.inner_text()
        if price < cheapest_price:
            cheapest_price = price
            cheapest_title = title
    return cheapest_title
