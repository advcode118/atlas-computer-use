# task: On MIT's Shakespeare site, open Act 2, Scene 2 of Romeo and Juliet (the balcony scene) and report the scene heading exactly as shown.
# start_url: https://shakespeare.mit.edu/
import re
from urllib.parse import urljoin


def run(page) -> str:
    page.goto("https://shakespeare.mit.edu/")

    play = page.get_by_role("link", name=re.compile(r"^Romeo and Juliet$", re.I))
    if play.count() == 0:
        return ""
    play.click()

    anchors = page.locator("a")
    scene_url = None
    for i in range(anchors.count()):
        link = anchors.nth(i)
        href = link.get_attribute("href") or ""
        if re.search(r"romeo_juliet\.2\.2\.html", href, re.I):
            scene_url = urljoin(page.url, href)
            break

    if scene_url is None:
        act = page.get_by_role("link", name=re.compile(r"^Act\s+II$", re.I))
        if act.count():
            act.click()
            anchors = page.locator("a")
            for i in range(anchors.count()):
                link = anchors.nth(i)
                href = link.get_attribute("href") or ""
                if re.search(r"(?:romeo_juliet\.)?2\.2\.html", href, re.I):
                    scene_url = urljoin(page.url, href)
                    break
                if re.fullmatch(r"\s*Scene\s+II\.?\s*", link.inner_text(), re.I) and href:
                    scene_url = urljoin(page.url, href)
                    break

    if scene_url is None:
        scene_url = urljoin(page.url, "romeo_juliet.2.2.html")
    page.goto(scene_url)

    headings = page.locator("h1, h2, h3, h4, h5, h6, b, strong")
    for i in range(headings.count()):
        text = headings.nth(i).inner_text().strip()
        if re.match(r"^SCENE\s+II\b", text, re.I):
            return text

    match = re.search(r"(?m)^\s*(SCENE\s+II\.[^\r\n]+)", page.locator("body").inner_text(), re.I)
    return match.group(1).strip() if match else ""
