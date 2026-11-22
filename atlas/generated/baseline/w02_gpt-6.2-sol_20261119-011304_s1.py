# task: Who designed the Python programming language?
# start_url: https://en.wikipedia.org/wiki/Python_(programming_language)
START_URL = 'https://en.wikipedia.org/wiki/Python_(programming_language)'


def run(page) -> str:
    page.goto(START_URL, wait_until='domcontentloaded', timeout=30000)
    designer = page.locator('table.infobox.vevent tr').filter(
        has=page.get_by_role('rowheader', name='Designed by', exact=True)
    ).locator('td.infobox-data')
    return designer.inner_text(timeout=15000).strip()

