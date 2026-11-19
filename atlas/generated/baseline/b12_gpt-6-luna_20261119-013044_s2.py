# task: How many stars is 'The Complete Maus (Maus #1-2)' rated? You can find it in the Sequential Art category.
# start_url: https://books.toscrape.com/
import re
from urllib.parse import urljoin


def run(page) -> str:
    page.goto("https://books.toscrape.com/")

    category_url = None
    links = page.locator("ul.nav.nav-list a")
    for i in range(links.count()):
        link = links.nth(i)
        if (link.inner_text() or "").strip() == "Sequential Art":
            href = link.get_attribute("href")
            if href:
                category_url = urljoin(page.url, href)
                break
    if not category_url:
        return ""

    page.goto(category_url)
    for _ in range(10):
        products = page.locator("article.product_pod")
        for i in range(products.count()):
            product = products.nth(i)
            link = product.locator("h3 a")
            title = link.get_attribute("title") or link.inner_text()
            if title.strip() == "The Complete Maus (Maus #1-2)":
                classes = product.locator("p.star-rating").get_attribute("class") or ""
                rating = re.search(r"\b(One|Two|Three|Four|Five)\b", classes)
                return rating.group(1) + " stars" if rating else ""
        next_link = page.locator("li.next a")
        if not next_link.count():
            break
        href = next_link.get_attribute("href")
        if not href:
            break
        page.goto(urljoin(page.url, href))
    return ""
