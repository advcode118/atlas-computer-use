# task: Starting from the Python programming language article, go to the article on its designer and tell me his date of birth.
# start_url: https://en.wikipedia.org/wiki/Python_(programming_language)
import re


def run(page) -> str:
    page.goto("https://en.wikipedia.org/wiki/Python_(programming_language)")
    link = page.locator("#mw-content-text a").filter(has_text=re.compile(r"^\s*Guido van Rossum\s*$")).first
    href = link.get_attribute("href") if link.count() else None
    if href:
        page.goto(page.url.split("/wiki/")[0] + href if href.startswith("/") else href)
    else:
        page.goto("https://en.wikipedia.org/wiki/Guido_van_Rossum")
    rows = page.locator("table.infobox tr")
    for i in range(rows.count()):
        row = rows.nth(i)
        label = row.locator("th").inner_text().strip() if row.locator("th").count() else ""
        if label == "Born":
            text = row.inner_text()
            match = re.search(r"\b\d{1,2} [A-Za-z]+ \d{4}\b", text)
            if match:
                return match.group(0)
    return ""
