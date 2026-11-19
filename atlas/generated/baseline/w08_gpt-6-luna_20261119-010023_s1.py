# task: What is the title of today's featured article on the English Wikipedia main page?
# start_url: https://en.wikipedia.org/wiki/Main_Page
from urllib.parse import unquote


def run(page) -> str:
    page.goto("https://en.wikipedia.org/wiki/Main_Page")
    links = page.locator("div#mp-tfa a[href^='/wiki/']")
    for i in range(links.count()):
        link = links.nth(i)
        href = link.get_attribute("href") or ""
        if href.startswith("/wiki/File:") or href.startswith("/wiki/Wikipedia:"):
            continue
        title = link.get_attribute("title")
        if title:
            return title
        return unquote(href.split("/wiki/", 1)[1].replace("_", " "))
    return ""
