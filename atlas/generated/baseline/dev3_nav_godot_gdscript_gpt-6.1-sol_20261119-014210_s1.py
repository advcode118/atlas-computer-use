# task: From the Godot Engine documentation home, open the main language reference page for GDScript.
# start_url: https://docs.godotengine.org/en/stable/
from urllib.parse import urljoin

START_URL = 'https://docs.godotengine.org/en/stable/'

def run(page) -> str:
    page.goto(START_URL)
    link = page.locator('a[href*="gdscript/gdscript_basics.html"]').first
    if link.count():
        page.goto(urljoin(page.url, link.get_attribute('href')))
    else:
        page.goto(urljoin(START_URL, 'tutorials/scripting/gdscript/gdscript_basics.html'))
    heading = page.locator('h1').first
    heading.wait_for(state='visible')
    return heading.inner_text().replace('', '').replace('¶', '').strip()

