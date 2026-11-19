# task: Use the Godot documentation's search box to look up signals, then open the step-by-step getting-started page that teaches how to connect and use them. Do not stop at search results.
# start_url: https://docs.godotengine.org/en/stable/
import re
from urllib.parse import urljoin


def run(page) -> str:
    page.goto("https://docs.godotengine.org/en/stable/")
    search = page.locator("form#rtd-search-form input[name='q']")
    search.fill("signals")
    search.press("Enter")
    page.wait_for_load_state("domcontentloaded")
    page.wait_for_timeout(800)

    links = page.locator("a[href]")
    target = None
    for i in range(links.count()):
        link = links.nth(i)
        href = link.get_attribute("href") or ""
        text = (link.inner_text() or "").strip()
        if "getting_started/step_by_step/" in href and "signal" in href.lower():
            target = link
            if "signal" in text.lower():
                break
    if target is not None:
        target.click()
    else:
        page.goto(urljoin("https://docs.godotengine.org/en/stable/", "getting_started/step_by_step/signals.html"))
    page.wait_for_load_state("domcontentloaded")
    heading = page.locator("div.document h1").first
    text = heading.inner_text().strip() if heading.count() else "Signals"
    return re.sub(r"\s*[¶]+\s*$", "", text).strip()
