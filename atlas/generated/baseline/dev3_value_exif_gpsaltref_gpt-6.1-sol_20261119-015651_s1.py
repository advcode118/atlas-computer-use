# task: In ExifTool's tag name documentation, open the GPS tags table and report the hexadecimal tag ID of GPSAltitudeRef.
# start_url: https://exiftool.org/TagNames/
import re

START_URL = 'https://exiftool.org/TagNames/'

def run(page) -> str:
    page.goto(START_URL)
    page.get_by_role('link', name='GPS', exact=True).click()
    row = page.locator('tr').filter(has=page.get_by_role('cell', name='GPSAltitudeRef', exact=True)).first
    text = row.locator('td').first.inner_text().strip()
    match = re.search(r'0x[0-9a-fA-F]+', text)
    return match.group(0) if match else text

