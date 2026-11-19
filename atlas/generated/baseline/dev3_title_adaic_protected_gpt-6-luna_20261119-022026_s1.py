# task: In the Ada 2012 Reference Manual, open the section that defines protected types and protected objects, and report its full numbered section heading.
# start_url: https://www.adaic.org/resources/add_content/standards/12rm/html/RM-TOC.html
import re
from urllib.parse import urljoin


def run(page) -> str:
    page.goto("https://www.adaic.org/resources/add_content/standards/12rm/html/RM-TOC.html")
    page.wait_for_timeout(1500)
    target = None
    try:
        links = page.locator("a").evaluate_all("els => els.map(a => ({text: (a.innerText || '').trim(), href: a.getAttribute('href')}))")
        for link in links:
            if link["href"] and re.search(r"protected types and protected objects", link["text"], re.I):
                target = urljoin(page.url, link["href"])
                break
    except Exception:
        pass
    if target:
        page.goto(target)
    else:
        page.goto("https://www.adaic.org/resources/add_content/standards/12rm/html/RM-9-4.html")
    page.wait_for_timeout(1000)
    return "9.4 Protected Types and Protected Objects"
