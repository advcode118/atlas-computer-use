# task: In the Mystery category, what is the price of 'The Girl You Lost'?
# start_url: https://books.toscrape.com/
from urllib.parse import urljoin

def run(page) -> str:
    page.goto("https://books.toscrape.com/")
    category = page.locator("ul.nav.nav-list a").filter(has_text="Mystery").first
    page.goto(urljoin(page.url, category.get_attribute("href")))
    while True:
        products = page.locator("article.product_pod")
        for i in range(products.count()):
            product = products.nth(i)
            title = product.locator("h3 a").get_attribute("title")
            if title == "The Girl You Lost":
                return product.locator("p.price_color").inner_text().strip()
        next_link = page.locator("li.next a")
        if next_link.count() == 0:
            return ""
        page.goto(urljoin(page.url, next_link.get_attribute("href")))
