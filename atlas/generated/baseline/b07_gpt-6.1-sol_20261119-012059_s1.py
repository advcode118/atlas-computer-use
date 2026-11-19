# task: What is the title of the first book listed in the Travel category?
# start_url: https://books.toscrape.com/
def run(page) -> str:
    page.goto('https://books.toscrape.com/')
    page.get_by_role('link', name='Travel', exact=True).click()
    book = page.locator('article.product_pod h3 a').first
    book.wait_for(state='visible')
    title = book.get_attribute('title')
    return title.strip() if title else book.inner_text().strip()

