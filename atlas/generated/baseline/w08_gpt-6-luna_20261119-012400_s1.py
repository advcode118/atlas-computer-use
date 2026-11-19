# task: What is the title of today's featured article on the English Wikipedia main page?
# start_url: https://en.wikipedia.org/wiki/Main_Page
import re
from urllib.parse import unquote


def run(page) -> str:
    page.goto("https://en.wikipedia.org/wiki/Main_Page")
    first_p = page.locator("div#mp-tfa p").first
    bold = first_p.locator("b, strong").first
    if bold.count():
        phrase = " ".join(bold.inner_text().split())
        links = page.locator("div#mp-tfa a[href*='/wiki/']")
        for i in range(links.count()):
            link = links.nth(i)
            if " ".join(link.inner_text().split()) == phrase:
                title = link.get_attribute("title")
                if title:
                    return title
                href = link.get_attribute("href") or ""
                return unquote(href.rsplit("/wiki/", 1)[-1]).replace("_", " ")
        if phrase:
            return phrase
    link = page.locator("div#mp-tfa a[href*='/wiki/']").first
    if link.count():
        return link.get_attribute("title") or link.inner_text().strip()
    return ""
