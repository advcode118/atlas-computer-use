# task: Complete the Formy web form with first name Alex, last name Example and job title Tester, submit it, and report the success message shown afterwards.
# start_url: https://formy-project.herokuapp.com/form
def run(page) -> str:
    page.goto('https://formy-project.herokuapp.com/form')
    page.locator('#first-name').fill('Alex')
    page.locator('#last-name').fill('Example')
    page.locator('#job-title').fill('Tester')
    page.get_by_role('link', name='Submit', exact=True).click()
    page.wait_for_url('**/thanks')
    message = page.locator('.alert-success')
    message.wait_for(state='visible')
    return message.inner_text().strip()

