# task: In the Mystery category, what does 'Sharp Objects' cost?
# start_url: https://books.toscrape.com/
import re
from urllib.parse import urljoin

def run(page) -> str:
    page.goto("https://books.toscrape.com/")

    product = page.locator("article.product_pod").filter(
        has_text=re.compile(r"Sharp Objects", re.I)
    )
    price = product.locator("p.price_color")
    if price.count():
        return price.first.inner_text().strip()

    link = page.locator("article.product_pod a").filter(
        has_text=re.compile(r"Sharp Objects", re.I)
    )
    if link.count():
        page.goto(urljoin(page.url, link.first.get_attribute("href") or ""))
        price = page.locator("p.price_color")
        if price.count():
            return price.first.inner_text().strip()
    return ""
