# task: Which category does the book 'The Requiem Red' belong to?
# start_url: https://books.toscrape.com/
def run(page) -> str:
    page.goto("https://books.toscrape.com/", timeout=20000)
    book = page.locator("article.product_pod h3 a").get_by_text("The Requiem Red", exact=True)
    # Match the title link itself rather than searching inside it.
    book = page.locator("article.product_pod h3 a").and_(page.get_by_role("link", name="The Requiem Red", exact=True))
    book.click(timeout=15000)
    category = page.locator("ul.breadcrumb li").nth(-2)
    return category.inner_text(timeout=10000).strip()

