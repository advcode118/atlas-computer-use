# task: What is the total price of all the books in the Science category added together?
# start_url: https://books.toscrape.com/
from decimal import Decimal
from urllib.parse import urljoin


def run(page) -> str:
    page.goto('https://books.toscrape.com/')
    science = page.locator('ul.nav.nav-list').get_by_role('link', name='Science', exact=True)
    science.click()

    total = Decimal('0.00')
    while True:
        prices = page.locator('ol.row > li article.product_pod p.price_color')
        prices.first.wait_for(state='visible')
        for text in prices.all_text_contents():
            total += Decimal(text.strip().removeprefix('£').replace(',', ''))

        next_link = page.locator('li.next a')
        if next_link.count() == 0:
            break
        href = next_link.get_attribute('href')
        if not href:
            break
        page.goto(urljoin(page.url, href))

    return f'£{total:.2f}'
