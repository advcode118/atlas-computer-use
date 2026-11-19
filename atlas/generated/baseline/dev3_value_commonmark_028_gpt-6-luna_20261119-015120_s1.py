# task: On the CommonMark site, find the list of all versions of the specification and report the release date of version 0.28, as written there.
# start_url: https://commonmark.org/
import re


def run(page) -> str:
    page.goto("https://commonmark.org/")

    spec_link = page.locator('a[href*="spec.commonmark.org"]').first
    if spec_link.count():
        href = spec_link.get_attribute("href")
        if href:
            page.goto(href)

    date_pattern = re.compile(r"\b\d{4}-\d{2}-\d{2}\b")
    version_links = page.locator('a[href*="0.28"]')
    for i in range(version_links.count()):
        link = version_links.nth(i)
        for ancestor in (link.locator("xpath=.."), link.locator("xpath=../.."), link.locator("xpath=../../..")):
            text = ancestor.inner_text()
            match = date_pattern.search(text)
            if match:
                return match.group(0)

    text = page.locator("body").inner_text()
    for match in re.finditer(r"0\.28", text):
        nearby = text[max(0, match.start() - 100):match.end() + 150]
        date = date_pattern.search(nearby)
        if date:
            return date.group(0)

    page.goto("https://spec.commonmark.org/0.28/")
    text = page.locator("body").inner_text()
    date = date_pattern.search(text)
    return date.group(0) if date else ""
