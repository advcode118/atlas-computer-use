# task: How many books are there in the Poetry category?
# start_url: https://books.toscrape.com/
import re

def run(page) -> str:
    page.goto('https://books.toscrape.com/')
    page.get_by_role('link', name='Poetry', exact=True).click()
    text = page.locator('form.form-horizontal').inner_text()
    match = re.search(r'(\d+)\s+results?', text)
    if match:
        return match.group(1)
    total = page.locator('article.product_pod').count()
    while page.locator('li.next a').count():
        page.locator('li.next a').click()
        total += page.locator('article.product_pod').count()
    return str(total)

