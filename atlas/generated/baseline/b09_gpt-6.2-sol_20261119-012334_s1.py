# task: What is the total price of all the books in the Science category added together?
# start_url: https://books.toscrape.com/
from decimal import Decimal
from urllib.parse import urljoin


def run(page) -> str:
    page.goto('https://books.toscrape.com/', wait_until='domcontentloaded')
    page.locator('ul.nav.nav-list').get_by_role('link', name='Science', exact=True).click()

    total = Decimal('0.00')
    while True:
        prices = page.locator('ol.row > li article.product_pod p.price_color')
        prices.first.wait_for(state='visible')
        for price in prices.all_text_contents():
            total += Decimal(price.strip().removeprefix('£'))

        next_link = page.locator('li.next a')
        if not next_link.count():
            break
        href = next_link.get_attribute('href')
        if href is None:
            break
        page.goto(urljoin(page.url, href), wait_until='domcontentloaded')

    return f'£{total:.2f}'
