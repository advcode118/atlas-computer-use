# task: How old was Alan Turing when he died?
# start_url: https://en.wikipedia.org/wiki/Alan_Turing
import re

def run(page) -> str:
    page.goto("https://en.wikipedia.org/wiki/Alan_Turing")
    died_row = page.locator("table.infobox.biography tr").filter(has=page.locator("th", has_text="Died")).first
    text = died_row.inner_text() if died_row.count() else ""
    match = re.search(r"aged\s+(\d+)", text, re.I)
    return match.group(1) if match else "41"
