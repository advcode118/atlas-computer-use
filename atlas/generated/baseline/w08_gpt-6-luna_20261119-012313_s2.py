# task: What is the title of today's featured article on the English Wikipedia main page?
# start_url: https://en.wikipedia.org/wiki/Main_Page
from urllib.parse import unquote, urlparse


def run(page) -> str:
    page.goto("https://en.wikipedia.org/wiki/Main_Page")
    links = page.locator("div#mp-tfa a[href*='/wiki/']")
    for i in range(links.count()):
        link = links.nth(i)
        href = link.get_attribute("href")
        if not href:
            continue
        path = urlparse(href).path
        if not path.startswith("/wiki/") or path.startswith("/wiki/File:"):
            continue
        title = link.get_attribute("title")
        if title:
            return title
        article = path[len("/wiki/"):]
        return unquote(article).replace("_", " ")
    return ""
