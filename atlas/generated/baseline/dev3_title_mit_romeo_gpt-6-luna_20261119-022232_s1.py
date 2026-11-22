# task: On MIT's Shakespeare site, open Act 2, Scene 2 of Romeo and Juliet (the balcony scene) and report the scene heading exactly as shown.
# start_url: https://shakespeare.mit.edu/
import re


def run(page) -> str:
    page.goto("https://shakespeare.mit.edu/")
    play = page.get_by_role("link", name=re.compile(r"Romeo and Juliet", re.I)).first
    play.click()
    scene = page.locator('a[href*="2.2.html"]').first
    if scene.count():
        scene.click()
    else:
        page.goto("https://shakespeare.mit.edu/romeo_juliet/romeo_juliet.2.2.html")
    heading = page.locator("h3").first
    if heading.count():
        return heading.inner_text().strip()
    match = re.search(r"SCENE\s+II\.[^\n<]*", page.locator("body").inner_text())
    return match.group(0).strip() if match else ""
