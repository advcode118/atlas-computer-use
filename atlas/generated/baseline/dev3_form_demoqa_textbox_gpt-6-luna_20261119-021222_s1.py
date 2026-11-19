# task: On the DemoQA text box demo, enter the full name Alex Example and the email alex@example.com, submit, and report the name line shown in the output.
# start_url: https://demoqa.com/text-box
def run(page) -> str:
    page.goto("https://demoqa.com/text-box")
    page.get_by_placeholder("Full Name").fill("Alex Example")
    page.get_by_placeholder("name@example.com").fill("alex@example.com")
    page.locator("button#submit").click()
    name_line = page.locator("#name")
    name_line.wait_for(state="visible")
    return name_line.inner_text().strip()
