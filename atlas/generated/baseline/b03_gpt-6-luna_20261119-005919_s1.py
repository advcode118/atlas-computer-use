# task: In the Mystery category, what is the price of 'The Girl You Lost'?
# start_url: https://books.toscrape.com/
import re


def run(page) -> str:
    page.goto("https://books.toscrape.com/")
    page.locator("ul.nav.nav-list a").filter(has_text=re.compile(r"^Mystery$")).click()
    for _ in range(10):
        products = page.locator("article.product_pod")
        for i in range(products.count()):
            product = products.nth(i)
            title = product.locator("h3 a").get_attribute("title") or product.locator("h3 a").inner_text()
            if title.strip() == "The Girl You Lost":
                return product.locator("p.price_color").inner_text().strip()
        next_link = page.locator("li.next a")
        if not next_link.count():
            break
        next_link.click()
    return ""
