# task: How many stars is 'The Complete Maus (Maus #1-2)' rated? You can find it in the Sequential Art category.
# start_url: https://books.toscrape.com/
START_URL = 'https://books.toscrape.com/'


def run(page) -> str:
    page.goto(START_URL)
    page.get_by_role('link', name='Sequential Art', exact=True).click()
    title = 'The Complete Maus (Maus #1-2)'
    ratings = {'One': '1', 'Two': '2', 'Three': '3', 'Four': '4', 'Five': '5'}
    while True:
        book = page.locator('article.product_pod').filter(has=page.locator(f'h3 a[title="{title}"]'))
        if book.count():
            classes = book.locator('p.star-rating').get_attribute('class') or ''
            for token in classes.split():
                if token in ratings:
                    return ratings[token]
            raise ValueError('Star rating not found')
        next_link = page.locator('li.next a')
        if not next_link.count():
            raise ValueError('Book not found in Sequential Art')
        next_link.click()

