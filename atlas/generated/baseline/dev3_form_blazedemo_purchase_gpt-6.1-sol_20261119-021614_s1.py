# task: On BlazeDemo, find flights from Boston to London, choose any flight, complete the purchase form with the name Alex Example, and report the thank-you heading on the confirmation page.
# start_url: https://blazedemo.com/
def run(page) -> str:
    page.goto('https://blazedemo.com/')
    page.select_option('select[name="fromPort"]', label='Boston')
    page.select_option('select[name="toPort"]', label='London')
    page.locator('input[type="submit"]').click()
    page.locator('input[value="Choose This Flight"]').first.click()
    page.locator('input[name="inputName"]').fill('Alex Example')
    page.locator('input[name="address"]').fill('123 Example Street')
    page.locator('input[name="city"]').fill('Boston')
    page.locator('input[name="state"]').fill('MA')
    page.locator('input[name="zipCode"]').fill('02101')
    page.locator('select[name="cardType"]').select_option(label='Visa')
    page.locator('input[name="creditCardNumber"]').fill('4111111111111111')
    page.locator('input[name="creditCardMonth"]').fill('12')
    page.locator('input[name="creditCardYear"]').fill('2030')
    page.locator('input[name="nameOnCard"]').fill('Alex Example')
    page.locator('input[value="Purchase Flight"]').click()
    return page.locator('h1').inner_text().strip()

