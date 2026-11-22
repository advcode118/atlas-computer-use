# task: From the fish shell home page, open the getting-started guide for new users in the current documentation.
# start_url: https://fishshell.com/
def run(page) -> str:
    page.goto('https://fishshell.com/')
    page.locator('a.tutorial-link').click()
    heading = page.locator('h1').first
    heading.wait_for(state='visible')
    return heading.inner_text().replace('¶', '').strip()

