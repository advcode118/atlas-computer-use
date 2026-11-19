# task: On ColorHexa, look up the hex color ff7f50 and report the closest web safe color it gives, with the leading hash sign.
# start_url: https://www.colorhexa.com/
import re

START_URL = 'https://www.colorhexa.com/'

def run(page) -> str:
    page.goto(START_URL)
    page.locator('#search-input').fill('ff7f50')
    page.locator('#search-submit').click()
    page.wait_for_url('**/ff7f50')
    text = page.locator('body').inner_text()
    match = re.search(r'closest\s+web\s*safe\s+color[^#]{0,120}(#[0-9a-fA-F]{6})', text, re.I)
    if match:
        return match.group(1)
    rows = page.locator('tr').all()
    for row in rows:
        content = row.inner_text()
        if re.search(r'web\s*safe', content, re.I):
            match = re.search(r'#[0-9a-fA-F]{6}', content)
            if match:
                return match.group(0)
    raise ValueError('Closest web safe color not found')
