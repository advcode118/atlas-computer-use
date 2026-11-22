# task: In the Mystery category, what does 'Sharp Objects' cost?
# start_url: https://books.toscrape.com/
def run(page) -> str:
    page.goto('https://books.toscrape.com/')
    page.get_by_role('link', name='Mystery', exact=True).click()
    while True:
        book = page.locator('article.product_pod').filter(has=page.locator('h3 a[title="Sharp Objects"]'))
        if book.count():
            price = book.first.query_selector('p.price_color')
            if price is not None:
                return price.inner_text().strip()
        next_link = page.query_selector('li.next a')
        if next_link is None:
            return ''
        next_link.click()

