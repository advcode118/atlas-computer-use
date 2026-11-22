# task: Find the Wikipedia article about the Rust programming language and tell me who designed it.
# start_url: https://en.wikipedia.org/wiki/Main_Page
import re


def run(page) -> str:
    page.goto('https://en.wikipedia.org/wiki/Main_Page', timeout=15000)
    page.goto('https://en.wikipedia.org/wiki/Rust_(programming_language)', timeout=15000)
    designer = page.locator('table.infobox tr').filter(has=page.get_by_role('rowheader', name='Designed by', exact=True)).locator('td').first
    if designer.count():
        return re.sub(r'\[\d+\]', '', designer.inner_text(timeout=5000)).strip()
    article = page.locator('#mw-content-text').inner_text(timeout=5000)
    match = re.search(r'\bGraydon Hoare\b', article)
    return match.group(0) if match else ''
