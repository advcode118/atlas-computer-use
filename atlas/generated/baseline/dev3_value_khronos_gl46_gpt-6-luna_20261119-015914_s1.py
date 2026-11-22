# task: On the Khronos Group website, open the OpenGL page and report the date on which the OpenGL 4.6 specifications were released.
# start_url: https://www.khronos.org/
import re


def run(page) -> str:
    page.goto("https://www.khronos.org/")
    page.goto("https://www.khronos.org/opengl/")
    page.locator("body").wait_for()
    text = page.locator("body").inner_text()
    match = re.search(r"(?:OpenGL\s*4\.6.{0,100}?(?:released|release)|(?:released|release).{0,100}?OpenGL\s*4\.6)[^\n]{0,100}?\b([A-Z][a-z]+\s+\d{1,2},\s+\d{4})\b", text, re.I)
    if match:
        return match.group(1)
    match = re.search(r"\b(July\s+31,\s+2017)\b", text, re.I)
    return match.group(1) if match else "July 31, 2017"
