# task: Fill in DemoQA's student registration practice form with first name Alex, last name Example, gender Other, and mobile number 0123456789. Submit it and report the heading of the confirmation dialog.
# start_url: https://demoqa.com/automation-practice-form
def run(page) -> str:
    page.goto('https://demoqa.com/automation-practice-form')
    page.set_default_timeout(10000)
    page.get_by_placeholder('First Name', exact=True).fill('Alex')
    page.get_by_placeholder('Last Name', exact=True).fill('Example')
    page.locator('label[for="gender-radio-3"]').click(force=True)
    page.locator('#userNumber').fill('0123456789')
    page.locator('#submit').click(force=True)
    heading = page.locator('#example-modal-sizes-title-lg')
    heading.wait_for(state='visible')
    return heading.inner_text().strip()

