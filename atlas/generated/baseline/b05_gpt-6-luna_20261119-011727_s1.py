# task: How many copies of 'Myriad (Prentor #1)' are in stock? It is in the Fantasy category.
# start_url: https://books.toscrape.com/
import re
from urllib.parse import urljoin


def run(page) -> str:
    page.goto("https://books.toscrape.com/")

    fantasy_url = None
    for link in page.locator("ul.nav.nav-list a").all():
        if link.inner_text().strip() == "Fantasy":
            fantasy_url = urljoin(page.url, link.get_attribute("href") or "")
            break
    if not fantasy_url:
        return ""

    page.goto(fantasy_url)
    product_url = None
    for _ in range(10):
        product = page.locator('article.product_pod a[title="Myriad (Prentor #1)"]').first
        if product.count():
            product_url = urljoin(page.url, product.get_attribute("href") or "")
            break
        next_link = page.locator("li.next a").first
        if not next_link.count():
            break
        page.goto(urljoin(page.url, next_link.get_attribute("href") or ""))

    if not product_url:
        return ""
    page.goto(product_url)
    availability = page.locator("p.instock.availability").first
    if not availability.count():
        return ""
    match = re.search(r"\((\d+)\s+available\)", availability.inner_text())
    return match.group(1) if match else ""
