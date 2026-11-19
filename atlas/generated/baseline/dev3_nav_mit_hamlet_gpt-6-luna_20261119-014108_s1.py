# task: On MIT's Complete Works of William Shakespeare site, open the whole text of the tragedy about the Prince of Denmark as one single page.
# start_url: https://shakespeare.mit.edu/
import re


def run(page) -> str:
    page.goto("https://shakespeare.mit.edu/")
    page.get_by_role("link", name="Hamlet", exact=True).click()
    full_text_link = page.locator('a[href*="full.html"]')
    if full_text_link.count():
        full_text_link.first.click()
    else:
        page.get_by_role("link", name=re.compile(r"entire play", re.I)).click()
    heading = page.locator("h1, h2").first
    return heading.inner_text().strip() if heading.count() else page.title()
