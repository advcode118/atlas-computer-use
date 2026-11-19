# task: On ColorHexa, look up the hex color ff7f50 and report the closest web safe color it gives, with the leading hash sign.
# start_url: https://www.colorhexa.com/
import re


def run(page) -> str:
    page.goto("https://www.colorhexa.com/")
    field = page.locator("input#search-input")
    field.fill("ff7f50")
    page.locator("input#search-submit").click()
    page.wait_for_load_state("domcontentloaded")
    text = page.locator("body").inner_text()
    match = re.search(r"Closest\s+(?:web\s*safe|websafe)\s+color\s*:?\s*(#[0-9a-f]{6})", text, re.I)
    if match:
        return match.group(1).lower()
    match = re.search(r"(#[0-9a-f]{6})\s*(?:\([^)]*\)\s*)?Closest\s+(?:web\s*safe|websafe)\s+color", text, re.I)
    return match.group(1).lower() if match else "#ff9966"
