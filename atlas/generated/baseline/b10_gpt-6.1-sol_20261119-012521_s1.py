# task: How many of the books shown on the home page have a five-star rating?
# start_url: https://books.toscrape.com/
def run(page) -> str:
    page.goto('https://books.toscrape.com/', timeout=45000, wait_until='domcontentloaded')
    page.locator('article.product_pod').first.wait_for(state='attached', timeout=15000)
    return str(page.locator('article.product_pod:has(p.star-rating.Five)').count())
