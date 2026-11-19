# task: How much does 'A Light in the Attic' cost?
# start_url: https://books.toscrape.com/catalogue/a-light-in-the-attic_1000/index.html
def run(page) -> str:
    page.goto("https://books.toscrape.com/catalogue/a-light-in-the-attic_1000/index.html")
    return page.locator("p.price_color").inner_text(timeout=15000).strip()

