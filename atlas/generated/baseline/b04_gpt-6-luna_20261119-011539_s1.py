# task: What is the UPC of the book 'Tipping the Velvet'?
# start_url: https://books.toscrape.com/
import re
import json
from urllib.parse import urljoin

def run(page) -> str:
    page.goto("https://books.toscrape.com/")
    link = page.locator("article.product_pod a").filter(has_text="Tipping the Velvet").first
    href = link.get_attribute("href")
    if not href:
        return ""
    page.goto(urljoin(page.url, href))
    rows = page.locator("table.table-striped tr")
    for i in range(rows.count()):
        row = rows.nth(i)
        if row.locator("th").inner_text().strip() == "UPC":
            return row.locator("td").inner_text().strip()
    return ""
