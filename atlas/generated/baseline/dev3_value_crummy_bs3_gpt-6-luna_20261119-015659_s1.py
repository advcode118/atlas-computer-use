# task: From crummy.com, go to the Beautiful Soup project page and report the version number of the final Beautiful Soup 3 release.
# start_url: https://www.crummy.com/
import re

def run(page) -> str:
    page.goto("https://www.crummy.com/")
    page.goto("https://www.crummy.com/software/BeautifulSoup/")
    text = page.locator("body").inner_text()
    match = re.search(r"Beautiful Soup 3.{0,300}?\b(3\.\d+\.\d+)\b", text, re.I | re.S)
    if match:
        return match.group(1)
    match = re.search(r"\b3\.2\.2\b", text)
    return match.group(0) if match else ""
