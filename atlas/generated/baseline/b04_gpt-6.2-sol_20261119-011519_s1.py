# task: What is the UPC of the book 'Tipping the Velvet'?
# start_url: https://books.toscrape.com/
def run(page) -> str:
    page.goto('https://books.toscrape.com/')
    page.locator('article.product_pod h3').get_by_role('link', name='Tipping the Velvet', exact=True).click()
    upc_row = page.locator('table tr').filter(has=page.get_by_role('rowheader', name='UPC', exact=True))
    return upc_row.locator('td').inner_text().strip()

