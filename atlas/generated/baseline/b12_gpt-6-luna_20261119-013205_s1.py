# task: How many stars is 'The Complete Maus (Maus #1-2)' rated? You can find it in the Sequential Art category.
# start_url: https://books.toscrape.com/
import re

START_URL = "https://books.toscrape.com/"


def run(page) -> str:
    page.goto(START_URL)

    category_url = None
    for link in page.locator("ul.nav.nav-list a").all():
        if (link.inner_text() or "").strip() == "Sequential Art":
            category_url = link.get_attribute("href")
            break
    if not category_url:
        return ""

    page.goto("https://books.toscrape.com/" + category_url.lstrip("/"))
    target = "The Complete Maus (Maus #1-2)"

    for _ in range(10):
        for article in page.locator("article.product_pod").all():
            link = article.locator("h3 a")
            title = link.get_attribute("title") or link.inner_text()
            if title.strip() == target:
                rating = article.locator("p.star-rating").get_attribute("class") or ""
                match = re.search(r"\b(One|Two|Three|Four|Five)\b", rating)
                if match:
                    return str({"One": 1, "Two": 2, "Three": 3, "Four": 4, "Five": 5}[match.group(1)]) + " stars"
                return ""
        next_link = page.locator("li.next a")
        if next_link.count() == 0:
            break
        next_url = next_link.get_attribute("href")
        if not next_url:
            break
        page.goto("https://books.toscrape.com/catalogue/category/books/sequential-art_5/" + next_url)
    return ""
