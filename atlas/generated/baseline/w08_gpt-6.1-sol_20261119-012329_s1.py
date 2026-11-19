# task: What is the title of today's featured article on the English Wikipedia main page?
# start_url: https://en.wikipedia.org/wiki/Main_Page
def run(page) -> str:
    page.goto('https://en.wikipedia.org/wiki/Main_Page')
    article = page.locator('#mp-tfa p b a').first
    if article.count() == 0:
        article = page.locator('#mp-tfa p a').first
    if article.count() == 0:
        return ''
    return (article.get_attribute('title') or article.inner_text()).strip()

