# task: How many stars is 'The Complete Maus (Maus #1-2)' rated? You can find it in the Sequential Art category.
# start_url: https://books.toscrape.com/
import re
from urllib.parse import urljoin


def run(page) -> str:
    page.goto("https://books.toscrape.com/", wait_until="domcontentloaded")

    category_url = None
    for link in page.locator("ul.nav.nav-list a").all():
        if (link.inner_text() or "").strip() == "Sequential Art":
            category_url = link.get_attribute("href")
            break
    if not category_url:
        return ""

    page.goto(urljoin(page.url, category_url), wait_until="domcontentloaded")
    for _ in range(10):
        for book in page.locator("article.product_pod").all():
            title_link = book.locator("h3 a")
            title = title_link.get_attribute("title") or title_link.inner_text()
            if title.strip() == "The Complete Maus (Maus #1-2)":
                rating = book.locator("p.star-rating").get_attribute("class") or ""
                match = re.search(r"star-rating\s+(\w+)", rating)
                if match:
                    names = {"One": "1 star", "Two": "2 stars", "Three": "3 stars", "Four": "4 stars", "Five": "5 stars"}
                    return names.get(match.group(1), match.group(1))
                return ""
        next_link = page.locator("li.next a")
        if next_link.count() == 0:
            break
        href = next_link.get_attribute("href")
        if not href:
            break
        page.goto(urljoin(page.url, href), wait_until="domcontentloaded")
    return ""
