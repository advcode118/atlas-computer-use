# task: How many books are there in the Poetry category?
# start_url: https://books.toscrape.com/
import re
from urllib.parse import urljoin


def run(page) -> str:
    page.goto("https://books.toscrape.com/")
    category_links = page.locator("ul.nav.nav-list a")
    category_url = None
    for i in range(category_links.count()):
        link = category_links.nth(i)
        if link.inner_text().strip() == "Poetry":
            category_url = link.get_attribute("href")
            break
    if not category_url:
        return "0"

    page.goto(urljoin("https://books.toscrape.com/", category_url))
    total = 0
    while True:
        total += page.locator("article.product_pod").count()
        next_link = page.locator("li.next a")
        if not next_link.count():
            break
        href = next_link.get_attribute("href")
        if not href:
            break
        page.goto(urljoin(page.url, href))
    return str(total)
