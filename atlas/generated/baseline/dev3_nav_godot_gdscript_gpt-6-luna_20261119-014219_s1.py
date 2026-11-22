# task: From the Godot Engine documentation home, open the main language reference page for GDScript.
# start_url: https://docs.godotengine.org/en/stable/
import re


def run(page) -> str:
    page.goto("https://docs.godotengine.org/en/stable/")
    link = page.locator('a[href*="tutorials/scripting/gdscript/index.html"]').first
    if link.count():
        link.click()
    else:
        page.goto("https://docs.godotengine.org/en/stable/tutorials/scripting/gdscript/index.html")
    heading = page.locator("h1").first.inner_text().strip()
    return re.sub(r"\s*[¶]+$", "", heading).strip()
