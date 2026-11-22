# task: In the Mystery category, what is the price of 'The Girl You Lost'?
# start_url: https://books.toscrape.com/
import re


def run(page) -> str:
    page.goto("https://books.toscrape.com/")

    category_url = None
    for link in page.locator("ul.nav.nav-list a").all():
        if (link.inner_text() or "").strip() == "Mystery":
            category_url = link.get_attribute("href")
            break
    if not category_url:
        return ""

    page.goto("https://books.toscrape.com/" + category_url.lstrip("/"))
    for _ in range(10):
        for book in page.locator("article.product_pod").all():
            title = book.locator("h3 a").get_attribute("title") or book.locator("h3 a").inner_text()
            if title.strip() == "The Girl You Lost":
                return (book.locator("p.price_color").inner_text() or "").strip()
        next_link = page.locator("li.next a")
        if next_link.count() == 0:
            break
        next_url = next_link.get_attribute("href")
        if not next_url:
            break
        page.goto("https://books.toscrape.com/catalogue/category/books/mystery_3/" + next_url)
    return ""
