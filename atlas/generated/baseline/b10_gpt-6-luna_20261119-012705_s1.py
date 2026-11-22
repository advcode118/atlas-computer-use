# task: How many of the books shown on the home page have a five-star rating?
# start_url: https://books.toscrape.com/
from playwright.sync_api import Page

def run(page: Page) -> str:
    page.goto("https://books.toscrape.com/")
    return str(page.locator("article.product_pod p.star-rating.Five").count())
