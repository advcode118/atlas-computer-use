# task: On ColorHexa, look up the hex color ff7f50 and report the closest web safe color it gives, with the leading hash sign.
# start_url: https://www.colorhexa.com/
import re


def run(page) -> str:
    page.goto('https://www.colorhexa.com/')
    page.goto('https://www.colorhexa.com/ff7f50')
    text = page.locator('body').inner_text()
    match = re.search(r'closest\s+web\s*safe\s+colou?r\s+is\s*(#[0-9a-fA-F]{6})', text, re.I)
    if not match:
        match = re.search(r'web\s*safe[^#\n]{0,100}(#[0-9a-fA-F]{6})', text, re.I)
    return match.group(1) if match else ''

