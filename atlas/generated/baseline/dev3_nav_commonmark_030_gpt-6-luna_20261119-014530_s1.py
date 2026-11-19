# task: From the CommonMark home page, open the version of the CommonMark specification that was published in June 2021.
# start_url: https://commonmark.org/
import re


def run(page) -> str:
    page.goto("https://commonmark.org/")
    page.locator('a[href="https://spec.commonmark.org/"]').click()
    page.wait_for_load_state("domcontentloaded")

    links = page.locator("a")
    target = None
    version_link = None
    for i in range(links.count()):
        link = links.nth(i)
        text = (link.inner_text() or "").strip()
        href = link.get_attribute("href") or ""
        if re.search(r"June\s+2021|2021-06", text, re.I):
            target = link
            break
        if re.search(r"/0\.30/?(?:$|[?#])", href):
            version_link = link
    if target is None:
        target = version_link
    if target is not None:
        target.click()
        page.wait_for_load_state("domcontentloaded")
    heading = page.locator("h1").first
    return heading.inner_text().strip() if heading.count() else (page.title() or "").strip()
