# task: What is the UPC of the book 'Tipping the Velvet'?
# start_url: https://books.toscrape.com/
def run(page) -> str:
    page.goto('https://books.toscrape.com/')
    page.locator('article.product_pod h3 a').filter(has_text='Tipping the Velvet').click()
    row = page.locator('table tr').filter(has=page.locator('th', has_text='UPC'))
    return row.locator('td').inner_text().strip()

