# task: On MIT's Shakespeare site, open Act 2, Scene 2 of Romeo and Juliet (the balcony scene) and report the scene heading exactly as shown.
# start_url: https://shakespeare.mit.edu/
import re
from urllib.parse import urljoin

def run(page) -> str:
    page.goto('https://shakespeare.mit.edu/')
    page.get_by_role('link', name='Romeo and Juliet', exact=True).click()
    link = page.locator('a[href$="romeo_juliet.2.2.html"]').first
    if link.count():
        link.click()
    else:
        page.goto(urljoin(page.url, 'romeo_juliet.2.2.html'))
    heading = page.locator('h3').first
    if heading.count():
        return heading.inner_text().strip()
    return page.get_by_text(re.compile(r'^SCENE II\.')).first.inner_text().strip()

