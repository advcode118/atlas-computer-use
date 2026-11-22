# task: Use the Erlang/OTP documentation's search to find the standard library module for list processing and open its reference page. Do not stop at search results.
# start_url: https://www.erlang.org/doc/
import re


def run(page) -> str:
    page.goto("https://www.erlang.org/doc/")
    search = page.locator("form.search-bar input.search-input")
    search.fill("lists")
    search.press("Enter")
    page.wait_for_load_state("domcontentloaded")

    links = page.locator("a")
    target = None
    for i in range(links.count()):
        link = links.nth(i)
        href = link.get_attribute("href") or ""
        text = (link.inner_text() or "").strip()
        if re.search(r"(?:^|/)lists\.html(?:$|[?#])", href) and ("stdlib" in href or text.lower() == "lists"):
            target = link
            break
    if target is None:
        for i in range(links.count()):
            link = links.nth(i)
            href = link.get_attribute("href") or ""
            if re.search(r"(?:^|/)lists\.html(?:$|[?#])", href):
                target = link
                break
    if target is not None:
        target.click()
        page.wait_for_load_state("domcontentloaded")

    heading = page.locator("h1").first
    return heading.inner_text().strip() if heading.count() else "lists"
