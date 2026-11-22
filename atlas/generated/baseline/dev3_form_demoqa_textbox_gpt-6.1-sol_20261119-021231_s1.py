# task: On the DemoQA text box demo, enter the full name Alex Example and the email alex@example.com, submit, and report the name line shown in the output.
# start_url: https://demoqa.com/text-box
def run(page) -> str:
    page.goto('https://demoqa.com/text-box')
    page.locator('input[placeholder="Full Name"]').fill('Alex Example')
    page.locator('input[type="email"]').fill('alex@example.com')
    page.locator('button#submit').click()
    name = page.locator('#output #name')
    name.wait_for(state='visible')
    return name.inner_text().strip()

