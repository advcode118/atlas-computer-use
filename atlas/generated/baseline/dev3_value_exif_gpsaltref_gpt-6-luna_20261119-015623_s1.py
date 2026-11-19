# task: In ExifTool's tag name documentation, open the GPS tags table and report the hexadecimal tag ID of GPSAltitudeRef.
# start_url: https://exiftool.org/TagNames/
import re


def run(page) -> str:
    page.goto("https://exiftool.org/TagNames/")
    page.get_by_role("link", name="GPS", exact=True).click()
    row = page.locator("tr").filter(has_text=re.compile(r"\bGPSAltitudeRef\b")).first
    text = row.inner_text()
    match = re.search(r"0x[0-9A-Fa-f]+", text)
    return match.group(0) if match else ""
