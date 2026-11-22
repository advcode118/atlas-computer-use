# task: Which category does the book 'The Requiem Red' belong to?
# start_url: https://books.toscrape.com/
def run(page) -> str:
    page.goto("https://books.toscrape.com/")
    page.locator("article.product_pod h3").get_by_role("link", name="The Requiem Red", exact=True).click()
    return page.locator("ul.breadcrumb li").nth(2).inner_text().strip()

