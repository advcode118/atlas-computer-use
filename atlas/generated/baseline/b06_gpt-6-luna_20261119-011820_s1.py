# task: How many books are there in the Poetry category?
# start_url: https://books.toscrape.com/
import re
from urllib.parse import urljoin


def run(page) -> str:
    page.goto("https://books.toscrape.com/")
    poetry = page.locator("ul.nav.nav-list a").filter(has_text=re.compile(r"^Poetry$"))
    poetry.click()
    total = 0
    while True:
        total += page.locator("article.product_pod").count()
        next_link = page.locator("li.next a")
        if next_link.count() == 0:
            break
        page.goto(urljoin(page.url, next_link.get_attribute("href")))
    return str(total)
