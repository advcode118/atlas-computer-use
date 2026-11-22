# task: What is the title of today's featured article on the English Wikipedia main page?
# start_url: https://en.wikipedia.org/wiki/Main_Page
def run(page) -> str:
    page.goto('https://en.wikipedia.org/wiki/Main_Page')
    featured = page.locator('div#mp-tfa p b a').first
    return (featured.get_attribute('title') or featured.inner_text()).strip()

