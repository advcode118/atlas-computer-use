# task: From the CommonMark home page, open the version of the CommonMark specification that was published in June 2021.
# start_url: https://commonmark.org/
import re


def run(page) -> str:
    page.goto("https://commonmark.org/")
    page.get_by_role("link", name="spec.commonmark.org", exact=True).click()
    page.wait_for_load_state("domcontentloaded")

    links = page.locator("a")
    target_index = None
    version_index = None
    for i in range(links.count()):
        link = links.nth(i)
        text = (link.inner_text() or "").strip()
        href = link.get_attribute("href") or ""
        if re.search(r"June\s+2021|2021-06", text, re.I):
            target_index = i
            break
        if re.search(r"/0\.30/?(?:$|[?#])", href):
            version_index = i

    index = target_index if target_index is not None else version_index
    if index is not None:
        links.nth(index).click()
        page.wait_for_load_state("domcontentloaded")

    heading = page.locator("h1").first
    return heading.inner_text().strip() if heading.count() else (page.title() or "").strip()
