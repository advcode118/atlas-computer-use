# task: How much does 'A Light in the Attic' cost?
# start_url: https://books.toscrape.com/catalogue/a-light-in-the-attic_1000/index.html
from playwright.sync_api import Page

def run(page: Page) -> str:
    page.goto("https://books.toscrape.com/catalogue/a-light-in-the-attic_1000/index.html")
    price = page.locator("p.price_color").first
    return price.inner_text().strip() if price.count() else ""
