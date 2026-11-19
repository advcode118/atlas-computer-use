# task: On the Shady Meadows B&B demo site, send the contact form with name Alex Example, email alex@example.com, phone 01234567890, subject Booking enquiry, and a message of at least twenty characters. Report the thank-you heading that appears.
# start_url: https://automationintesting.online/
import re

START_URL = "https://automationintesting.online/"

def run(page) -> str:
    page.goto(START_URL)
    form = page.locator('form').filter(has=page.locator('#email'))
    form.locator('input[type="text"]').first.fill('Alex Example')
    form.locator('#email').fill('alex@example.com')
    form.locator('#phone').fill('01234567890')
    form.locator('#subject').fill('Booking enquiry')
    form.locator('textarea').fill('Hello, I would like to enquire about booking a room for an upcoming stay.')
    form.get_by_role('button', name=re.compile('submit|send', re.I)).click()
    heading = page.get_by_role('heading', name=re.compile(r'thank', re.I)).first
    heading.wait_for(state='visible')
    return heading.inner_text().strip()

