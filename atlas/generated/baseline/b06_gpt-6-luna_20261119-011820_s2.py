# task: How many books are there in the Poetry category?
# start_url: https://books.toscrape.com/
import re
from urllib.parse import urljoin


def run(page) -> str:
    page.goto("https://books.toscrape.com/")

    category_links = page.locator("ul.nav.nav-list ul > li a")
    poetry_url = None
    for i in range(category_links.count()):
        link = category_links.nth(i)
        text = link.text_content()
        if text and text.strip() == "Poetry":
            href = link.get_attribute("href")
            if href:
                poetry_url = urljoin(page.url, href)
                break

    if not poetry_url:
        raise RuntimeError("Poetry category link not found")

    page.goto(poetry_url)
    total = 0
    while True:
        total += page.locator("article.product_pod").count()
        next_link = page.locator("li.next a")
        if next_link.count() == 0:
            break
        href = next_link.get_attribute("href")
        if not href:
            break
        page.goto(urljoin(page.url, href))

    return str(total)
