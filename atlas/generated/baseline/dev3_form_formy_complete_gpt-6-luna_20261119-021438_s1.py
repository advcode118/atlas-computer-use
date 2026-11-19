# task: Complete the Formy web form with first name Alex, last name Example and job title Tester, submit it, and report the success message shown afterwards.
# start_url: https://formy-project.herokuapp.com/form
def run(page) -> str:
    page.goto("https://formy-project.herokuapp.com/form")
    page.locator("input#first-name").fill("Alex")
    page.locator("input#last-name").fill("Example")
    page.locator("input#job-title").fill("Tester")
    page.locator("a.btn.btn-lg").click()
    heading = page.locator("h1").first
    heading.wait_for()
    return heading.inner_text().strip()
