# task: From the Godot Engine documentation home, open the main language reference page for GDScript.
# start_url: https://docs.godotengine.org/en/stable/
import re


def run(page) -> str:
    page.goto("https://docs.godotengine.org/en/stable/")
    page.goto("https://docs.godotengine.org/en/stable/tutorials/scripting/gdscript/index.html")
    heading = page.locator("h1").first
    heading.wait_for(state="visible")
    return re.sub(r"\s*\s*$", "", heading.inner_text()).strip()
