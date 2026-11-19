# task: On the Shady Meadows B&B demo site, send the contact form with name Alex Example, email alex@example.com, phone 01234567890, subject Booking enquiry, and a message of at least twenty characters. Report the thank-you heading that appears.
# start_url: https://automationintesting.online/
import re


def run(page) -> str:
    page.goto("https://automationintesting.online/")
    form = page.locator("div.col-lg-8 div.card.shadow div.card-body.p-4 form")
    form.locator("input").first.fill("Alex Example")
    form.locator("input#email").fill("alex@example.com")
    form.locator("input#phone").fill("01234567890")
    form.locator("input#subject").fill("Booking enquiry")
    form.locator("textarea").first.fill("I would like to enquire about making a booking.")
    form.locator("div.d-grid button.btn").click()
    page.wait_for_function(
        "Array.from(document.querySelectorAll('h1,h2,h3,h4')).some(h => /thank/i.test(h.innerText))",
        timeout=15000,
    )
    for heading in page.locator("h1,h2,h3,h4").all():
        text = heading.inner_text().strip()
        if re.search(r"thank", text, re.I):
            return text
    return ""
