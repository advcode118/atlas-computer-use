# task: What is the first section heading after the introduction in the Wikipedia article on Tokyo?
# start_url: https://en.wikipedia.org/wiki/Tokyo
def run(page) -> str:
    page.goto('https://en.wikipedia.org/wiki/Tokyo', wait_until='domcontentloaded', timeout=30000)
    return page.locator('#mw-content-text .mw-parser-output h2').first.inner_text(timeout=15000).strip()

