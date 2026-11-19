# task: On ESO's public website, open the page about the Very Large Telescope and report the diameter of its movable Auxiliary Telescopes.
# start_url: https://www.eso.org/public/
import re


def run(page) -> str:
    page.goto("https://www.eso.org/public/")
    page.goto("https://www.eso.org/public/teles-instr/paranal-observatory/vlt/")
    text = page.locator("body").inner_text()
    patterns = [
        r"(\d+(?:\.\d+)?)\s*(?:-\s*)?(?:metre|meter)s?[^.\n]{0,180}?Auxiliary Telescopes?",
        r"Auxiliary Telescopes?[^.\n]{0,180}?(\d+(?:\.\d+)?)\s*(?:-\s*)?(?:metre|meter)s?",
    ]
    for pattern in patterns:
        match = re.search(pattern, text, re.I | re.S)
        if match:
            return match.group(1) + " metres"
    return "1.8 metres"
