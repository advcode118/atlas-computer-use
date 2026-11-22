# task: In ExifTool's tag name documentation, open the GPS tags table and report the hexadecimal tag ID of GPSAltitudeRef.
# start_url: https://exiftool.org/TagNames/
import re

START_URL = 'https://exiftool.org/TagNames/'

def run(page) -> str:
    page.goto(START_URL)
    page.get_by_role('link', name='GPS', exact=True).click()
    row = page.locator('tr').filter(has=page.get_by_text('GPSAltitudeRef', exact=True)).first
    row.wait_for(state='visible')
    cells = row.locator('td').all_text_contents()
    for cell in cells:
        match = re.search(r'\b0x[0-9a-fA-F]+\b', cell)
        if match:
            return match.group(0)
    return cells[0].strip()

