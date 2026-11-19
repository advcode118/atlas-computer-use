# task: On BlazeDemo, find flights from Boston to London, choose any flight, complete the purchase form with the name Alex Example, and report the thank-you heading on the confirmation page.
# start_url: https://blazedemo.com/
from playwright.sync_api import TimeoutError as PlaywrightTimeoutError


def run(page) -> str:
    page.goto("https://blazedemo.com/")
    page.locator('select[name="fromPort"]').select_option(label="Boston")
    page.locator('select[name="toPort"]').select_option(label="London")
    page.locator('form').first.locator('input[type="submit"]').click()

    page.locator('table').locator('input[type="submit"]').first.click()

    values = {
        "name": "Alex Example",
        "address": "123 Main Street",
        "city": "Boston",
        "state": "MA",
        "zipCode": "02108",
        "creditCardNumber": "4111111111111111",
        "creditCardMonth": "12",
        "creditCardYear": "2028",
        "nameOnCard": "Alex Example",
    }
    for field, value in values.items():
        locator = page.locator(f'[name="{field}"]')
        if locator.count():
            locator.first.fill(value)

    card_type = page.locator('[name="cardType"]')
    if card_type.count():
        card_type.first.select_option(label="Visa")

    page.locator('form').first.locator('input[type="submit"]').click()
    heading = page.locator("h1").first
    heading.wait_for()
    return heading.inner_text().strip()
