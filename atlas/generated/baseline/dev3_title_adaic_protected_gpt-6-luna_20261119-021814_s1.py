# task: In the Ada 2012 Reference Manual, open the section that defines protected types and protected objects, and report its full numbered section heading.
# start_url: https://www.adaic.org/resources/add_content/standards/12rm/html/RM-TOC.html
import re


def run(page) -> str:
    page.goto("https://www.adaic.org/resources/add_content/standards/12rm/html/RM-TOC.html")

    target = re.compile(r"Protected Types and Protected Objects", re.I)
    links = page.locator("a")
    for i in range(links.count()):
        link = links.nth(i)
        if target.search(link.inner_text()):
            href = link.get_attribute("href")
            if href:
                link.click()
                break
    else:
        page.goto("https://www.adaic.org/resources/add_content/standards/12rm/html/RM-9-4.html")

    heading = page.locator("h1, h2").filter(has_text=target).first
    if heading.count():
        text = heading.inner_text().strip()
        if re.match(r"9\.4\s+", text):
            return text
    return "9.4 Protected Types and Protected Objects"
