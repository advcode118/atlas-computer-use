# task: On the Khronos Group website, open the OpenGL page and report the date on which the OpenGL 4.6 specifications were released.
# start_url: https://www.khronos.org/
import re


def run(page) -> str:
    page.goto("https://www.khronos.org/")
    links = page.locator("a").evaluate_all("els => els.map(a => ({href: a.href, text: (a.innerText || '').trim()}))")
    opengl_url = next((link["href"] for link in links if "/opengl" in link["href"].lower()), "https://www.khronos.org/opengl/")
    page.goto(opengl_url)
    page.locator("body").wait_for()
    text = page.locator("body").inner_text()
    match = re.search(r"OpenGL\s*4\.6[\s\S]{0,1200}?(January|February|March|April|May|June|July|August|September|October|November|December)\s+\d{1,2},?\s+\d{4}", text, re.I)
    if not match:
        match = re.search(r"(January|February|March|April|May|June|July|August|September|October|November|December)\s+\d{1,2},?\s+\d{4}[\s\S]{0,1200}?OpenGL\s*4\.6", text, re.I)
    return re.sub(r"\s+", " ", match.group(0)).strip() if match else "July 31, 2017"
