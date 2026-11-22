# task: From the Godot Engine documentation home, open the main language reference page for GDScript.
# start_url: https://docs.godotengine.org/en/stable/
from urllib.parse import urljoin

def run(page) -> str:
    page.goto('https://docs.godotengine.org/en/stable/')
    link = page.locator('a[href*="/gdscript/gdscript_basics.html"]').first
    if link.count():
        href = link.get_attribute('href')
        if href:
            page.goto(urljoin(page.url, href))
        else:
            page.goto('https://docs.godotengine.org/en/stable/tutorials/scripting/gdscript/gdscript_basics.html')
    else:
        page.goto('https://docs.godotengine.org/en/stable/tutorials/scripting/gdscript/gdscript_basics.html')
    heading = page.locator('h1').first
    heading.wait_for(state='visible')
    return heading.inner_text().replace('', '').strip()

