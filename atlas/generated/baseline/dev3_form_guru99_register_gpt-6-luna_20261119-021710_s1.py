# task: Register on the Guru99 Mercury Tours demo with first name Alex, last name Example, user name alexexample and password Demo1234, then report the sentence that thanks you for registering.
# start_url: https://demo.guru99.com/test/newtours/register.php
import re

START_URL = "https://demo.guru99.com/test/newtours/register.php"

def run(page) -> str:
    page.goto(START_URL)
    page.locator('input[name="firstName"]').fill("Alex")
    page.locator('input[name="lastName"]').fill("Example")
    page.locator('input[name="userName"]').fill("alexexample")
    password = page.locator('input[name="password"]')
    if password.count():
        password.fill("Demo1234")
    confirm = page.locator('input[name="confirmPassword"]')
    if confirm.count():
        confirm.fill("Demo1234")
    submit = page.locator('form input[type="submit"]')
    if not submit.count():
        submit = page.locator('form input[type="image"]')
    submit.first.click()
    page.wait_for_load_state("domcontentloaded")
    text = page.locator("body").inner_text()
    match = re.search(r"Thank you for registering\.", text, re.IGNORECASE)
    return match.group(0) if match else ""
