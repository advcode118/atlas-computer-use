# task: On BlazeDemo, find flights from Boston to London, choose any flight, complete the purchase form with the name Alex Example, and report the thank-you heading on the confirmation page.
# start_url: https://blazedemo.com/
def run(page) -> str:
    page.goto('https://blazedemo.com/')
    page.locator('select[name="fromPort"]').select_option(label='Boston')
    page.locator('select[name="toPort"]').select_option(label='London')
    page.get_by_role('button', name='Find Flights').click()
    page.get_by_role('button', name='Choose This Flight').first.click()
    page.locator('input[name="inputName"]').fill('Alex Example')
    page.locator('input[name="address"]').fill('123 Example Street')
    page.locator('input[name="city"]').fill('Boston')
    page.locator('input[name="state"]').fill('MA')
    page.locator('input[name="zipCode"]').fill('02108')
    page.locator('select[name="cardType"]').select_option(label='Visa')
    page.locator('input[name="creditCardNumber"]').fill('4111111111111111')
    page.locator('input[name="creditCardMonth"]').fill('12')
    page.locator('input[name="creditCardYear"]').fill('2028')
    page.locator('input[name="nameOnCard"]').fill('Alex Example')
    page.get_by_role('button', name='Purchase Flight').click()
    return page.locator('h1').inner_text().strip()

