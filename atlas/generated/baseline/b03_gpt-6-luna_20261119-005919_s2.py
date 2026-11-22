# task: In the Mystery category, what is the price of 'The Girl You Lost'?
# start_url: https://books.toscrape.com/
from urllib.parse import urljoin


def run(page) -> str:
    page.goto("https://books.toscrape.com/")
    page.goto("https://books.toscrape.com/catalogue/category/books/mystery_3/index.html")
    for _ in range(10):
        products = page.locator("article.product_pod")
        for i in range(products.count()):
            product = products.nth(i)
            link = product.locator("h3 a")
            title = link.get_attribute("title") or link.inner_text()
            if title.strip() == "The Girl You Lost":
                return product.locator("p.price_color").inner_text().strip()
        next_link = page.locator("li.next a")
        if not next_link.count():
            break
        href = next_link.get_attribute("href")
        if not href:
            break
        page.goto(urljoin(page.url, href))
    return ""
