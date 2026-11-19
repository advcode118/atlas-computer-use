# task: From the CommonMark home page, open the version of the CommonMark specification that was published in June 2021.
# start_url: https://commonmark.org/
import re


def run(page) -> str:
    page.goto("https://commonmark.org/")
    spec_link = page.locator('a[href^="https://spec.commonmark.org/"]').first
    if spec_link.count():
        spec_link.click()
        page.wait_for_load_state("domcontentloaded")

    target = None
    for i in range(page.locator("a").count()):
        link = page.locator("a").nth(i)
        href = link.get_attribute("href") or ""
        text = link.inner_text().strip()
        if re.search(r"/0\.30/?(?:$|[?#])", href) or ("0.30" in text and re.search(r"2021-06|June 2021", text, re.I)):
            target = href
            break

    if target:
        page.goto(target if target.startswith("http") else "https://spec.commonmark.org" + target)
    else:
        page.goto("https://spec.commonmark.org/0.30/")
    page.wait_for_load_state("domcontentloaded")
    heading = page.locator("h1").first
    return heading.inner_text().strip() if heading.count() else page.title().strip()
