# task: Starting from the Python programming language article, go to the article on its designer and tell me his date of birth.
# start_url: https://en.wikipedia.org/wiki/Python_(programming_language)
def run(page) -> str:
    page.goto('https://en.wikipedia.org/wiki/Python_(programming_language)', wait_until='domcontentloaded', timeout=20000)
    designer_row = page.locator('table.infobox tr').filter(has=page.get_by_text('Designed by', exact=True))
    designer_row.get_by_role('link', name='Guido van Rossum', exact=True).click(timeout=12000)
    birth_date = page.locator('table.infobox .bday').first.text_content(timeout=12000)
    if not birth_date:
        raise ValueError('Birth date not found')
    from_date = birth_date.strip().split('-')
    year, month, day = map(int, from_date)
    months = ('January', 'February', 'March', 'April', 'May', 'June', 'July', 'August', 'September', 'October', 'November', 'December')
    return f'{day} {months[month - 1]} {year}'
