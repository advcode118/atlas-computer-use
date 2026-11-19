# task: On MIT's Complete Works of William Shakespeare site, open the whole text of the tragedy about the Prince of Denmark as one single page.
# start_url: https://shakespeare.mit.edu/
import re

START_URL = "https://shakespeare.mit.edu/"

def run(page) -> str:
    page.goto(START_URL)
    page.get_by_role("link", name="Hamlet", exact=True).click()
    page.get_by_role("link", name=re.compile(r"Entire play", re.I)).click()
    heading = page.locator("h1").first
    if heading.count():
        return heading.inner_text().strip()
    heading = page.locator("h2").first
    if heading.count():
        return heading.inner_text().strip()
    return page.title().strip()

