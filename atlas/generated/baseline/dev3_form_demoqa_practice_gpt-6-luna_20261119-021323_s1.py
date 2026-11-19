# task: Fill in DemoQA's student registration practice form with first name Alex, last name Example, gender Other, and mobile number 0123456789. Submit it and report the heading of the confirmation dialog.
# start_url: https://demoqa.com/automation-practice-form
import re
import json

def run(page) -> str:
    page.goto("https://demoqa.com/automation-practice-form")
    page.get_by_placeholder("First Name").fill("Alex")
    page.get_by_placeholder("Last Name").fill("Example")
    page.locator("label[for='gender-radio-3']").click()
    page.locator("#userNumber").fill("0123456789")
    page.locator("#submit").click()
    heading = page.locator(".modal-title")
    heading.wait_for(state="visible")
    return heading.inner_text().strip()
