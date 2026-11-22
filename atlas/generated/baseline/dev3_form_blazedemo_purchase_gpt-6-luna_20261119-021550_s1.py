# task: On BlazeDemo, find flights from Boston to London, choose any flight, complete the purchase form with the name Alex Example, and report the thank-you heading on the confirmation page.
# start_url: https://blazedemo.com/
def run(page) -> str:
    page.goto("https://blazedemo.com/")
    page.locator('select[name="fromPort"]').select_option(label="Boston")
    page.locator('select[name="toPort"]').select_option(label="London")
    page.locator('input[type="submit"]').click()
    page.locator('input[type="submit"]').first.click()
    page.locator('input[name="inputName"]').fill("Alex Example")
    page.locator('input[type="submit"]').click()
    heading = page.locator("h1").first
    return heading.inner_text().strip()
