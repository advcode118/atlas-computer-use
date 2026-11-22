# task: From the Erlang/OTP documentation, open the first page of the Getting Started With Erlang user's guide.
# start_url: https://www.erlang.org/doc/
def run(page) -> str:
    page.goto('https://www.erlang.org/doc/')
    page.locator('div#top-content').get_by_role('link', name='Getting Started With Erlang', exact=True).first.click()
    heading = page.locator('h1').first
    heading.wait_for(state='visible')
    return heading.inner_text().strip()

