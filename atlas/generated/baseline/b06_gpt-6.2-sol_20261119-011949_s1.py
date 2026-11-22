# task: How many books are there in the Poetry category?
# start_url: https://books.toscrape.com/
import re


def run(page) -> str:
    page.goto('https://books.toscrape.com/')
    page.locator('ul.nav.nav-list').get_by_role('link', name='Poetry', exact=True).click()
    summary = page.locator('form.form-horizontal').inner_text()
    match = re.search(r'([\d,]+)\s+results?\s+found', summary, re.IGNORECASE)
    if match:
        return match.group(1).replace(',', '')

    total = 0
    while True:
        total += page.locator('ol.row > li.col-xs-6.col-sm-4').count()
        next_link = page.locator('li.next a')
        if not next_link.count():
            return str(total)
        next_link.click()

