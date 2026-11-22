# task: What is the total price of all the books in the Science category added together?
# start_url: https://books.toscrape.com/
from decimal import Decimal
from urllib.parse import urljoin
import re


def run(page) -> str:
    START_URL = "https://books.toscrape.com/"
    page.goto(START_URL)

    category_url = None
    links = page.locator("ul.nav.nav-list a")
    for i in range(links.count()):
        link = links.nth(i)
        text = " ".join(link.inner_text().split())
        href = link.get_attribute("href")
        if href and (text.casefold() == "science" or re.search(r"/science_\d+", href, re.I)):
            category_url = urljoin(page.url, href)
            break
    if not category_url:
        return ""

    page.goto(category_url)
    total = Decimal("0.00")
    while True:
        for text in page.locator("article.product_pod p.price_color").all_text_contents():
            match = re.search(r"\d+(?:\.\d+)?", text)
            if match:
                total += Decimal(match.group(0))
        next_link = page.locator("li.next a")
        next_href = next_link.get_attribute("href") if next_link.count() else None
        if not next_href:
            break
        page.goto(urljoin(page.url, next_href))

    return f"£{total:.2f}"
