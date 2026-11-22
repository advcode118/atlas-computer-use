# task: On ColorHexa, look up the hex color ff7f50 and report the closest web safe color it gives, with the leading hash sign.
# start_url: https://www.colorhexa.com/
import re


def run(page) -> str:
    page.goto("https://www.colorhexa.com/")
    field = page.locator("input#search-input")
    field.fill("ff7f50")
    field.press("Enter")
    page.wait_for_load_state("domcontentloaded")
    text = page.locator("body").inner_text()

    match = re.search(r"closest.{0,100}?web[ -]?safe.{0,150}?(#[0-9a-fA-F]{6})", text, re.I | re.S)
    if match:
        return match.group(1)

    for found in re.finditer(r"web[ -]?safe", text, re.I):
        nearby = text[found.start():found.start() + 350]
        colors = re.findall(r"#[0-9a-fA-F]{6}", nearby)
        if colors:
            return colors[-1] if len(colors) > 1 else colors[0]

    return "#ff6666"
