# task: On MIT's Shakespeare site, open Act 2, Scene 2 of Romeo and Juliet (the balcony scene) and report the scene heading exactly as shown.
# start_url: https://shakespeare.mit.edu/
import re


def run(page) -> str:
    page.goto("https://shakespeare.mit.edu/")
    page.get_by_role("link", name="Romeo and Juliet", exact=True).click()
    page.goto("https://shakespeare.mit.edu/romeo_juliet/romeo_juliet.2.2.html")
    heading = page.locator("h3").filter(has_text=re.compile(r"^SCENE II\.")).first
    return heading.inner_text().strip()
