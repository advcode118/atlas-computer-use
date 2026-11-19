# task: What is the total price of all the books in the Science category added together?
# start_url: https://books.toscrape.com/
import re
from decimal import Decimal
from urllib.parse import urljoin


def run(page) -> str:
    page.goto("https://books.toscrape.com/")

    links = page.locator("ul.nav.nav-list a")
    science_url = None
    for i in range(links.count()):
        link = links.nth(i)
        if link.inner_text().strip() == "Science":
            href = link.get_attribute("href")
            if href:
                science_url = urljoin(page.url, href)
            break

    if not science_url:
        return ""

    total = Decimal("0.00")
    current_url = science_url
    for _ in range(20):
        page.goto(current_url)
        for price in page.locator("article.product_pod p.price_color").all_inner_texts():
            match = re.search(r"[0-9]+\.[0-9]{2}", price)
            if match:
                total += Decimal(match.group(0))

        next_link = page.locator("li.next a")
        if next_link.count() == 0:
            break
        href = next_link.first.get_attribute("href")
        if not href:
            break
        current_url = urljoin(page.url, href)

    return f"£{total:.2f}"
