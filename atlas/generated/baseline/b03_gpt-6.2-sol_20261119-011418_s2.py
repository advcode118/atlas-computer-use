# task: In the Mystery category, what is the price of 'The Girl You Lost'?
# start_url: https://books.toscrape.com/
def run(page) -> str:
    page.goto('https://books.toscrape.com/', timeout=15000)
    page.locator('ul.nav.nav-list').get_by_role('link', name='Mystery', exact=True).click(timeout=10000)

    while True:
        book = page.locator('article.product_pod').filter(
            has=page.locator('h3').get_by_text('The Girl You Lost', exact=True)
        )
        if book.count():
            return book.first.locator('p.price_color').inner_text(timeout=5000).strip()

        next_link = page.locator('li.next a')
        if not next_link.count():
            return ''
        next_link.click(timeout=10000)

