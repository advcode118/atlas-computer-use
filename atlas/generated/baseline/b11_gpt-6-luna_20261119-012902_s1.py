# task: Which category does the book 'The Requiem Red' belong to?
# start_url: https://books.toscrape.com/
from urllib.parse import urljoin


def run(page) -> str:
    page.goto("https://books.toscrape.com/")
    book = page.locator("article.product_pod h3 a", has_text="The Requiem Red")
    if book.count() == 0:
        return ""
    href = book.first.get_attribute("href")
    if not href:
        return ""
    page.goto(urljoin(page.url, href))
    categories = page.locator("ul.breadcrumb li a")
    if categories.count() < 2:
        return ""
    return categories.last.inner_text().strip()
