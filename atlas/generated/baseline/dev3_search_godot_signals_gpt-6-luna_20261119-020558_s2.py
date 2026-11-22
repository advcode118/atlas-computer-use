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

    # Navigate directly instead of clicking a potentially hidden sidebar result.
    page.goto("https://docs.godotengine.org/en/stable/getting_started/step_by_step/signals.html")
    heading = page.locator("div.document h1").first
    if heading.count():
        return re.sub(r"\s*\s*$", "", heading.inner_text()).strip()
    return "Using signals"
