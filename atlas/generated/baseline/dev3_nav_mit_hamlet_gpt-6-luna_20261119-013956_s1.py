# task: On MIT's Complete Works of William Shakespeare site, open the whole text of the tragedy about the Prince of Denmark as one single page.
# start_url: https://shakespeare.mit.edu/
import re


def run(page) -> str:
    page.goto("https://shakespeare.mit.edu/")
    page.get_by_role("link", name="Hamlet", exact=True).click()
    page.get_by_role("link", name=re.compile(r"Entire Play", re.I)).click()
    heading = page.locator("h2").first
    return heading.inner_text().strip()
