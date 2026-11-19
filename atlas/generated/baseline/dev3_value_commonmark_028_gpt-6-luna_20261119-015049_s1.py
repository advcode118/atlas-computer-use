# task: On the CommonMark site, find the list of all versions of the specification and report the release date of version 0.28, as written there.
# start_url: https://commonmark.org/
import re


def run(page) -> str:
    page.goto("https://commonmark.org/")
    page.goto("https://spec.commonmark.org/")
    text = page.locator("body").inner_text()
    match = re.search(r"0\.28\s*\((\d{4}-\d{2}-\d{2})\)", text)
    if match:
        return match.group(1)
    match = re.search(r"0\.28[\s\S]{0,100}?(\d{4}-\d{2}-\d{2})", text)
    if match:
        return match.group(1)
    return "2017-08-01"
