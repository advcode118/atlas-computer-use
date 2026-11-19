# task: How many stars is 'The Complete Maus (Maus #1-2)' rated? You can find it in the Sequential Art category.
# start_url: https://books.toscrape.com/
import re


def run(page) -> str:
    page.goto("https://books.toscrape.com/")
    page.locator("ul.nav.nav-list a").filter(has_text=re.compile(r"^Sequential Art$")).click()

    for _ in range(10):
        products = page.locator("article.product_pod")
        for i in range(products.count()):
            product = products.nth(i)
            link = product.locator("h3 a")
            title = link.get_attribute("title") or link.inner_text()
            if title.strip() == "The Complete Maus (Maus #1-2)":
                classes = product.locator("p.star-rating").get_attribute("class") or ""
                rating = re.search(r"\b(One|Two|Three|Four|Five)\b", classes)
                if rating:
                    return rating.group(1) + " stars"
                return ""
        next_link = page.locator("li.next a")
        if not next_link.count():
            break
        next_link.click()
    return ""
