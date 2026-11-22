# task: How many stars is 'The Complete Maus (Maus #1-2)' rated? You can find it in the Sequential Art category.
# start_url: https://books.toscrape.com/
def run(page) -> str:
    page.goto('https://books.toscrape.com/')
    page.locator('ul.nav.nav-list').get_by_role('link', name='Sequential Art', exact=True).click()
    ratings = {'One': '1', 'Two': '2', 'Three': '3', 'Four': '4', 'Five': '5'}
    for _ in range(5):
        book = page.query_selector('article.product_pod:has(h3 a[title="The Complete Maus (Maus #1-2)"])')
        if book is not None:
            rating = book.query_selector('p.star-rating')
            if rating is not None:
                for token in (rating.get_attribute('class') or '').split():
                    if token in ratings:
                        return ratings[token]
            return ''
        next_link = page.query_selector('li.next a')
        if next_link is None:
            break
        next_link.click()
    return ''
