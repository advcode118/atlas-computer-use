# task: In the Mystery category, what does 'Sharp Objects' cost?
# start_url: https://books.toscrape.com/
START_URL = "https://books.toscrape.com/"


def run(page) -> str:
    page.goto(START_URL)
    page.locator("ul.nav.nav-list").get_by_role("link", name="Mystery", exact=True).click()
    book = page.locator("article.product_pod").filter(has=page.get_by_role("link", name="Sharp Objects", exact=True))
    return book.locator("p.price_color").inner_text().strip()

