# task: On the DemoQA text box demo, enter the full name Alex Example and the email alex@example.com, submit, and report the name line shown in the output.
# start_url: https://demoqa.com/text-box
from playwright.sync_api import TimeoutError as PlaywrightTimeoutError

def run(page) -> str:
    page.goto("https://demoqa.com/text-box")
    page.locator("#userName").fill("Alex Example")
    page.locator("#userEmail").fill("alex@example.com")
    page.locator("#submit").click()
    name_line = page.locator("#name")
    name_line.wait_for(state="visible")
    return name_line.inner_text()
