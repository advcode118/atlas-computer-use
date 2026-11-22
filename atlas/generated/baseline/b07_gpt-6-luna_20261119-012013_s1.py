# task: What is the title of the first book listed in the Travel category?
# start_url: https://books.toscrape.com/
def run(page) -> str:
    page.goto('https://books.toscrape.com/')
    page.locator('ul.nav.nav-list a', has_text='Travel').click()
    first_title = page.locator('article.product_pod h3 a').first
    return first_title.get_attribute('title')
