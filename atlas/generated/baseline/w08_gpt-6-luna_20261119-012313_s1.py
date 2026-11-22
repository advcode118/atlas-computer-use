# task: What is the title of today's featured article on the English Wikipedia main page?
# start_url: https://en.wikipedia.org/wiki/Main_Page
from urllib.parse import unquote

def run(page) -> str:
    page.goto("https://en.wikipedia.org/wiki/Main_Page")
    link = page.locator("div#mp-tfa a[href^='/wiki/']").first
    if link.count():
        title = link.get_attribute("title")
        if title:
            return title
        href = link.get_attribute("href")
        if href:
            return unquote(href.rsplit("/", 1)[-1]).replace("_", " ")
        return link.inner_text().strip()
    return ""
