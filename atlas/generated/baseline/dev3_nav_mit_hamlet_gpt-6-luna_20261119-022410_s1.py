# task: On MIT's Complete Works of William Shakespeare site, open the whole text of the tragedy about the Prince of Denmark as one single page.
# start_url: https://shakespeare.mit.edu/
import re


def run(page) -> str:
    page.goto("https://shakespeare.mit.edu/")
    page.get_by_role("link", name=re.compile(r"^Hamlet$", re.I)).click()
    page.wait_for_load_state("domcontentloaded")
    entire = page.locator('a[href*="full.html"]').first
    if entire.count():
        entire.click()
    else:
        page.get_by_role("link", name=re.compile(r"Entire Play", re.I)).click()
    page.wait_for_load_state("domcontentloaded")
    heading = page.locator("h1, h2").first
    return heading.inner_text().strip() if heading.count() else page.title()
