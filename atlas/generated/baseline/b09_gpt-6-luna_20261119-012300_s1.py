# task: What is the total price of all the books in the Science category added together?
# start_url: https://books.toscrape.com/
from decimal import Decimal
from urllib.parse import urljoin
import re

def run(page) -> str:
    START_URL = "https://books.toscrape.com/"
    page.goto(START_URL)

    science_link = page.locator("ul.nav.nav-list a").filter(has_text=re.compile(r"^Science$"))
    href = science_link.first.get_attribute("href") if science_link.count() else None
    if not href:
        return ""

    page.goto(urljoin(page.url, href))
    total = Decimal("0.00")
    while True:
        for text in page.locator("article.product_pod p.price_color").all_text_contents():
            match = re.search(r"[0-9]+(?:\.[0-9]+)?", text)
            if match:
                total += Decimal(match.group(0))
        next_link = page.locator("li.next a")
        next_href = next_link.get_attribute("href") if next_link.count() else None
        if not next_href:
            break
        page.goto(urljoin(page.url, next_href))

    return f"£{total:.2f}"
