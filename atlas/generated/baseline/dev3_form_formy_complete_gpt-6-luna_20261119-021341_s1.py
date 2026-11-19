# task: Complete the Formy web form with first name Alex, last name Example and job title Tester, submit it, and report the success message shown afterwards.
# start_url: https://formy-project.herokuapp.com/form
from playwright.sync_api import TimeoutError as PlaywrightTimeoutError


def run(page) -> str:
    page.goto("https://formy-project.herokuapp.com/form")
    page.locator("#first-name").fill("Alex")
    page.locator("#last-name").fill("Example")
    page.locator("#job-title").fill("Tester")
    page.get_by_role("link", name="Submit").click()
    heading = page.locator("h1").first
    heading.wait_for(state="visible", timeout=15000)
    return heading.inner_text().strip()
