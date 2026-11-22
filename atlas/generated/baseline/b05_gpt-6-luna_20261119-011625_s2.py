# task: How many copies of 'Myriad (Prentor #1)' are in stock? It is in the Fantasy category.
# start_url: https://books.toscrape.com/
import re


def run(page) -> str:
    page.goto("https://books.toscrape.com/")
    page.get_by_role("link", name="Fantasy", exact=True).click()

    for _ in range(10):
        books = page.locator("article.product_pod")
        for i in range(books.count()):
            book = books.nth(i)
            link = book.locator("h3 a")
            title = link.get_attribute("title") or link.inner_text()
            if title.strip() == "Myriad (Prentor #1)":
                link.click()
                availability = page.locator("div.product_main p.instock.availability")
                text = availability.inner_text()
                match = re.search(r"\((\d+) available\)", text)
                return match.group(1) if match else text.strip()
        next_link = page.locator("li.next a")
        if next_link.count() == 0:
            break
        next_link.click()
    return "Not found"
