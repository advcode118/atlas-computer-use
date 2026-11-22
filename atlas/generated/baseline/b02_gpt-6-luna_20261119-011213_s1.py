# task: In the Mystery category, what does 'Sharp Objects' cost?
# start_url: https://books.toscrape.com/
import re
import json
from urllib.parse import urljoin

def run(page) -> str:
    page.goto("https://books.toscrape.com/")
    mystery = page.locator("ul.nav.nav-list a").filter(has_text=re.compile(r"^Mystery$"))
    if mystery.count() == 0:
        return ""
    mystery.click()
    product = page.locator("article.product_pod").filter(has_text="Sharp Objects")
    price = product.locator("p.price_color")
    return price.inner_text().strip() if price.count() else ""
