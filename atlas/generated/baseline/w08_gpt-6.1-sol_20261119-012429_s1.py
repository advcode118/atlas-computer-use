# task: What is the title of today's featured article on the English Wikipedia main page?
# start_url: https://en.wikipedia.org/wiki/Main_Page
def run(page) -> str:
    page.goto('https://en.wikipedia.org/wiki/Main_Page')
    link = page.locator('#mp-tfa p b a').first
    if link.count() == 0:
        link = page.locator('#mp-tfa p a').first
    if link.count():
        return link.get_attribute('title') or link.inner_text().strip()
    return ''
