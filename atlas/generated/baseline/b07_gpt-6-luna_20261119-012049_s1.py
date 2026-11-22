# task: What is the title of the first book listed in the Travel category?
# start_url: https://books.toscrape.com/
from urllib.parse import urljoin

def run(page) -> str:
    page.goto("https://books.toscrape.com/")
    link = page.locator("ul.nav.nav-list a", has_text="Travel").first
    href = link.get_attribute("href")
    if not href:
        return ""
    page.goto(urljoin(page.url, href))
    first_book = page.locator("article.product_pod h3 a").first
    if first_book.count() == 0:
        return ""
    return first_book.get_attribute("title") or first_book.inner_text().strip()
