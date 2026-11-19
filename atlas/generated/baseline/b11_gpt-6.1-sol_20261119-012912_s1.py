# task: Which category does the book 'The Requiem Red' belong to?
# start_url: https://books.toscrape.com/
def run(page) -> str:
    page.goto('https://books.toscrape.com/')
    page.locator('article.product_pod h3 a[title="The Requiem Red"]').click()
    category = page.locator('ul.breadcrumb li').nth(2).locator('a')
    return category.inner_text().strip()

