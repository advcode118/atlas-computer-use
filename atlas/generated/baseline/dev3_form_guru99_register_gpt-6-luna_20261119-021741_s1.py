# task: Register on the Guru99 Mercury Tours demo with first name Alex, last name Example, user name alexexample and password Demo1234, then report the sentence that thanks you for registering.
# start_url: https://demo.guru99.com/test/newtours/register.php
import re


def run(page) -> str:
    page.goto("https://demo.guru99.com/test/newtours/register.php")

    form = page.locator("table form")
    values = {
        "firstName": "Alex",
        "lastName": "Example",
        "userName": "alexexample",
        "password": "Demo1234",
        "confirmPassword": "Demo1234",
    }
    for name, value in values.items():
        field = form.locator(f'[name="{name}"]')
        if field.count():
            field.fill(value)

    submit = form.locator('input[type="submit"]')
    if not submit.count():
        submit = form.locator('input[name="submit"]')
    submit.first.click()
    page.wait_for_load_state("domcontentloaded")

    text = page.locator("body").inner_text()
    match = re.search(r"Thank you for registering\.[^\n]*", text)
    if match:
        return match.group(0).strip()
    match = re.search(r"Thank you for registering\.", text)
    return match.group(0) if match else text.strip()
