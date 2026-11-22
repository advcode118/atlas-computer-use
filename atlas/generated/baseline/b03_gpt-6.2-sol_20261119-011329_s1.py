# task: In the Mystery category, what is the price of 'The Girl You Lost'?
# start_url: https://books.toscrape.com/
from urllib.parse import urljoin


def run(page) -> str:
    page.goto('https://books.toscrape.com/', timeout=15000)
    page.locator('ul.nav.nav-list a').get_by_text('Mystery', exact=True).click(timeout=10000)
    for _ in range(3):
        book = page.locator('article.product_pod').filter(has=page.locator('h3 a[title="The Girl You Lost"]'))
        if book.count():
            return book.first.locator('p.price_color').inner_text(timeout=5000).strip()
        next_link = page.query_selector('li.next a')
        if next_link is None:
            break
        href = next_link.get_attribute('href')
        if not href:
            break
        page.goto(urljoin(page.url, href), timeout=8000)
    return ''
