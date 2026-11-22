# task: What is the title of today's featured article on the English Wikipedia main page?
# start_url: https://en.wikipedia.org/wiki/Main_Page
def run(page) -> str:
    page.goto('https://en.wikipedia.org/wiki/Main_Page', wait_until='domcontentloaded')
    section = page.locator('#mp-tfa')
    featured = section.locator('p b a, p strong a')
    if not featured.count():
        featured = section.locator('p a[href^="/wiki/"]')
    if not featured.count():
        return ''
    link = featured.first
    return (link.get_attribute('title') or link.inner_text()).strip()

