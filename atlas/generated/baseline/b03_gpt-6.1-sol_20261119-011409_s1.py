# task: In the Mystery category, what is the price of 'The Girl You Lost'?
# start_url: https://books.toscrape.com/
from urllib.parse import urljoin

START_URL = "https://books.toscrape.com/"

def run(page) -> str:
    page.goto(START_URL)
    page.get_by_role("link", name="Mystery", exact=True).click()
    while True:
        book = page.locator('article.product_pod').filter(has=page.locator('h3 a[title="The Girl You Lost"]'))
        if book.count():
            return book.first.locator('p.price_color').inner_text().strip()
        next_link = page.query_selector('li.next a')
        if next_link is None:
            return "Not found"
        href = next_link.get_attribute('href')
        if href is None:
            return "Not found"
        page.goto(urljoin(page.url, href))

