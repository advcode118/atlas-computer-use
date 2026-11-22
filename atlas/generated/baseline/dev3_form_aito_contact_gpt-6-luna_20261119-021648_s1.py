# task: On the Shady Meadows B&B demo site, send the contact form with name Alex Example, email alex@example.com, phone 01234567890, subject Booking enquiry, and a message of at least twenty characters. Report the thank-you heading that appears.
# start_url: https://automationintesting.online/
import re


def run(page) -> str:
    page.goto("https://automationintesting.online/")
    form = page.locator("div.col-lg-8 div.card.shadow div.card-body.p-4 form")
    form.wait_for(state="visible")

    fields = [
        ("#name", 'input[name="name"]'),
        ("#email", 'input[name="email"]'),
        ("#phone", 'input[name="phone"]'),
        ("#subject", 'input[name="subject"]'),
    ]
    values = ["Alex Example", "alex@example.com", "01234567890", "Booking enquiry"]
    inputs = form.locator("input")
    for i, (selectors, value) in enumerate(zip(fields, values)):
        target = None
        for selector in selectors:
            candidate = form.locator(selector)
            if candidate.count():
                target = candidate
                break
        if target is None:
            target = inputs.nth(i)
        target.fill(value)

    message = "I would like to enquire about booking a stay."
    textarea = form.locator("textarea")
    if textarea.count():
        textarea.first.fill(message)
    else:
        form.locator('[name="message"]').fill(message)

    form.locator("button[type='submit'], button.btn").last.click()
    thank_you = page.locator("h1, h2, h3, h4").filter(has_text=re.compile("thank", re.I)).first
    thank_you.wait_for(state="visible", timeout=15000)
    return thank_you.inner_text().strip()
