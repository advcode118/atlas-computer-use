# task: On MIT's Shakespeare site, open Act 2, Scene 2 of Romeo and Juliet (the balcony scene) and report the scene heading exactly as shown.
# start_url: https://shakespeare.mit.edu/
import re

def run(page) -> str:
    page.goto('https://shakespeare.mit.edu/')
    page.get_by_role('link', name='Romeo and Juliet', exact=True).click()
    page.locator('a[href="romeo_juliet.2.2.html"]').click()
    heading = page.locator('h3').first
    heading.wait_for()
    return heading.inner_text().strip()

