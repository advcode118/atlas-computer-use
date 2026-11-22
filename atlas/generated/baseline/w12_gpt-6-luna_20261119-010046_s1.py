# task: Starting from the Python programming language article, go to the article on its designer and tell me his date of birth.
# start_url: https://en.wikipedia.org/wiki/Python_(programming_language)
import re


def run(page) -> str:
    page.goto("https://en.wikipedia.org/wiki/Python_(programming_language)")
    link = page.locator('table.infobox a[href*="Guido_van_Rossum"]').first
    href = link.get_attribute("href") if link.count() else None
    if href:
        page.goto("https://en.wikipedia.org" + href if href.startswith("/") else href)
    rows = page.locator("table.infobox tr")
    for i in range(rows.count()):
        row = rows.nth(i)
        label = row.locator("th").first
        if label.count() and label.inner_text().strip().lower() in ("born", "birth"):
            text = row.inner_text()
            match = re.search(r"\b\d{1,2} [A-Z][a-z]+ \d{4}\b", text)
            if match:
                return match.group(0)
    return ""
