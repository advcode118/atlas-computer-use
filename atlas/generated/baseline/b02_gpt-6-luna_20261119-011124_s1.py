# task: In the Mystery category, what does 'Sharp Objects' cost?
# start_url: https://books.toscrape.com/
from urllib.parse import urljoin


def run(page) -> str:
    page.goto("https://books.toscrape.com/")
    mystery = page.locator("ul.nav.nav-list a", has_text="Mystery").first
    href = mystery.get_attribute("href")
    if href:
        page.goto(urljoin(page.url, href))
    book = page.locator("article.product_pod").filter(has_text="Sharp Objects").first
    price = book.locator("p.price_color").first
    return price.inner_text().strip() if price.count() else ""
