# task: How many stars is 'The Complete Maus (Maus #1-2)' rated? You can find it in the Sequential Art category.
# start_url: https://books.toscrape.com/
import re
from urllib.parse import urljoin

START_URL = 'https://books.toscrape.com/'

def run(page) -> str:
    page.goto(START_URL)
    page.get_by_role('link', name='Sequential Art', exact=True).click()
    ratings = {'One': 1, 'Two': 2, 'Three': 3, 'Four': 4, 'Five': 5}
    while True:
        book = page.query_selector('article.product_pod:has(h3 a[title="The Complete Maus (Maus #1-2)"])')
        if book is not None:
            rating = book.query_selector('p.star-rating')
            if rating is not None:
                classes = (rating.get_attribute('class') or '').split()
                for word, number in ratings.items():
                    if word in classes:
                        return f'{number} stars'
        next_link = page.query_selector('li.next a')
        if next_link is None:
            return 'Not found'
        href = next_link.get_attribute('href')
        if not href:
            return 'Not found'
        page.goto(urljoin(page.url, href))

