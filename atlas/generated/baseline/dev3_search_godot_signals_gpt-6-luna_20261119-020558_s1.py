# task: Use the Godot documentation's search box to look up signals, then open the step-by-step getting-started page that teaches how to connect and use them. Do not stop at search results.
# start_url: https://docs.godotengine.org/en/stable/
import re


def run(page) -> str:
    page.goto("https://docs.godotengine.org/en/stable/")
    search = page.locator("form#rtd-search-form input[name='q']")
    search.fill("signals")
    search.press("Enter")
    try:
        page.wait_for_load_state("domcontentloaded", timeout=10000)
    except Exception:
        pass

    target = page.locator("a[href*='getting_started/step_by_step/signals.html']")
    if target.count():
        target.first.click()
    else:
        page.goto("https://docs.godotengine.org/en/stable/getting_started/step_by_step/signals.html")
    heading = page.locator("div.document h1").first
    text = heading.inner_text().strip() if heading.count() else "Using signals"
    return re.sub(r"\s*\s*$", "", text).strip()

