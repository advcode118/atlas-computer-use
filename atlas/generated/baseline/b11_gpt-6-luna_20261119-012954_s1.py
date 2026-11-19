# task: Which category does the book 'The Requiem Red' belong to?
# start_url: https://books.toscrape.com/
from urllib.parse import urljoin

START_URL = "https://books.toscrape.com/"

def run(page) -> str:
    page.goto(START_URL)
    product = page.locator("article.product_pod").filter(has=page.locator("h3 a[title='The Requiem Red']"))
    link = product.locator("h3 a").get_attribute("href") if product.count() else None
    if not link:
        return ""
    page.goto(urljoin(START_URL, link))
    crumbs = page.locator("ul.breadcrumb li a")
    if crumbs.count() >= 2:
        return crumbs.nth(1).inner_text().strip()
    return ""
