# task: Register on the Guru99 Mercury Tours demo with first name Alex, last name Example, user name alexexample and password Demo1234, then report the sentence that thanks you for registering.
# start_url: https://demo.guru99.com/test/newtours/register.php
import re

START_URL = 'https://demo.guru99.com/test/newtours/register.php'

def run(page) -> str:
    page.goto(START_URL)
    page.locator('input[name="firstName"]').fill('Alex')
    page.locator('input[name="lastName"]').fill('Example')
    page.locator('input[name="email"]').fill('alexexample')
    page.locator('input[name="password"]').fill('Demo1234')
    page.locator('input[name="confirmPassword"]').fill('Demo1234')
    page.locator('input[name="submit"]').click()
    page.get_by_text('Thank you for registering.', exact=False).first.wait_for()
    text = page.locator('body').inner_text()
    match = re.search(r'Thank you for registering\.', text)
    return match.group(0) if match else ''

