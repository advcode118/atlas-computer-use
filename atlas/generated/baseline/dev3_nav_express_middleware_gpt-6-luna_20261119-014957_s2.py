# task: From the Express.js home page, open the guide page that explains how to use middleware in an Express app.
# start_url: https://expressjs.com/
def run(page) -> str:
    page.goto("https://expressjs.com/")
    page.goto("https://expressjs.com/en/5x/guide/using-middleware")
    heading = page.locator("h1").first
    heading.wait_for()
    return heading.inner_text().strip()
