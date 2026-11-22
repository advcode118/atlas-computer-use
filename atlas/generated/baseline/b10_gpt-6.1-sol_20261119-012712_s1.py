# task: How many of the books shown on the home page have a five-star rating?
# start_url: https://books.toscrape.com/
def run(page) -> str:
    page.goto('https://books.toscrape.com/')
    page.locator('article.product_pod').first.wait_for(state='visible')
    return str(page.locator('article.product_pod').filter(has=page.locator('p.star-rating.Five')).count())
