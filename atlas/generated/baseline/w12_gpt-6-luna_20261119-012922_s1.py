# task: Starting from the Python programming language article, go to the article on its designer and tell me his date of birth.
# start_url: https://en.wikipedia.org/wiki/Python_(programming_language)
import re


def run(page) -> str:
    page.goto("https://en.wikipedia.org/wiki/Python_(programming_language)")
    link = page.locator('a[href="/wiki/Guido_van_Rossum"]').first
    if link.count():
        link.click()
    else:
        page.goto("https://en.wikipedia.org/wiki/Guido_van_Rossum")
    birth_date = page.locator(".infobox .bday").first
    if birth_date.count():
        return birth_date.inner_text().strip()
    born_row = page.locator(".infobox tr").filter(has=page.locator("th", has_text=re.compile("Born"))).first
    return born_row.inner_text().strip()
