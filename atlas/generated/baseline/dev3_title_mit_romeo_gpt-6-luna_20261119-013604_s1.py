# task: On MIT's Shakespeare site, open Act 2, Scene 2 of Romeo and Juliet (the balcony scene) and report the scene heading exactly as shown.
# start_url: https://shakespeare.mit.edu/
import re


def run(page) -> str:
    page.goto("https://shakespeare.mit.edu/")
    page.get_by_role("link", name="Romeo and Juliet", exact=True).click()
    scene_link = page.get_by_role("link", name=re.compile(r"Act II, Scene 2", re.I))
    scene_link.click()
    heading = page.get_by_text(re.compile(r"^SCENE II\.", re.I)).first
    return heading.inner_text().strip()
