# task: What is the title of today's featured article on the English Wikipedia main page?
# start_url: https://en.wikipedia.org/wiki/Main_Page
from urllib.parse import unquote, urlparse


def run(page) -> str:
    page.goto("https://en.wikipedia.org/wiki/Main_Page")
    links = page.locator("div#mp-tfa p > a[href*='/wiki/']")
    for i in range(links.count()):
        link = links.nth(i)
        href = link.get_attribute("href") or ""
        path = urlparse(href).path
        if "/wiki/" not in path:
            continue
        title = unquote(path.split("/wiki/", 1)[1]).replace("_", " ")
        if title and not title.startswith(("File:", "Wikipedia:")):
            return title
    return ""
