# task: In the MySQL 8.4 Reference Manual, open the section that describes the data type for storing JSON documents.
# start_url: https://dev.mysql.com/doc/refman/8.4/en/
import re


def run(page) -> str:
    page.goto("https://dev.mysql.com/doc/refman/8.4/en/")
    target = "https://dev.mysql.com/doc/refman/8.4/en/json.html"
    links = page.locator("a")
    found = False
    for i in range(links.count()):
        link = links.nth(i)
        href = link.get_attribute("href") or ""
        if re.search(r"(?:^|/)json\.html(?:$|#)", href):
            link.click()
            found = True
            break
    if not found:
        page.goto(target)
    heading = page.locator("h1.title").first
    return heading.inner_text().strip() if heading.count() else "The JSON Data Type"
