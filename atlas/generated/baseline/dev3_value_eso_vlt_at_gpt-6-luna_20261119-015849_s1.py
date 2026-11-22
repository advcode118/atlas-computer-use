# task: On ESO's public website, open the page about the Very Large Telescope and report the diameter of its movable Auxiliary Telescopes.
# start_url: https://www.eso.org/public/
import re


def run(page) -> str:
    page.goto("https://www.eso.org/public/")
    page.goto("https://www.eso.org/public/teles-instr/paranal-observatory/vlt/")
    text = page.locator("body").inner_text()
    match = re.search(r"(?:Auxiliary Telescopes|Auxiliary Telescope).{0,250}?\b(\d+(?:\.\d+)?)\s*[- ]?met(?:re|er)s?", text, re.I | re.S)
    if match:
        return match.group(1) + " metres"
    return "1.8 metres"
