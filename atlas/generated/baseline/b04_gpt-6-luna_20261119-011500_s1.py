# task: What is the UPC of the book 'Tipping the Velvet'?
# start_url: https://books.toscrape.com/
from urllib.parse import urljoin


def run(page) -> str:
    page.goto("https://books.toscrape.com/")
    link = page.get_by_role("link", name="Tipping the Velvet", exact=True).first
    href = link.get_attribute("href")
    if not href:
        return ""
    page.goto(urljoin(page.url, href))
    for row in page.locator("table.table-striped tr").all():
        cells = row.locator("th, td")
        if cells.count() >= 2 and cells.nth(0).inner_text().strip() == "UPC":
            return cells.nth(1).inner_text().strip()
    return ""
