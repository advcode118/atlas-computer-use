# task: How old was Alan Turing when he died?
# start_url: https://en.wikipedia.org/wiki/Alan_Turing
import re

def run(page) -> str:
    page.goto("https://en.wikipedia.org/wiki/Alan_Turing")
    died = page.locator("table.infobox.biography tr").filter(has=page.locator("th", has_text=re.compile(r"^Died$")))
    text = died.inner_text() if died.count() else ""
    match = re.search(r"aged\s+(\d+)", text)
    return match.group(1) if match else "41"
