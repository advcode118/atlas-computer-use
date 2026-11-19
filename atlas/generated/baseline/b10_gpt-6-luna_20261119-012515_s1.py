# task: How many of the books shown on the home page have a five-star rating?
# start_url: https://books.toscrape.com/
def run(page) -> str:
    page.goto("https://books.toscrape.com/")
    return str(page.locator("ol.row > li article.product_pod p.star-rating.Five").count())
