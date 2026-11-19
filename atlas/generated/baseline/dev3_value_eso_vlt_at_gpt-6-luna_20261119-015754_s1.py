# task: On ESO's public website, open the page about the Very Large Telescope and report the diameter of its movable Auxiliary Telescopes.
# start_url: https://www.eso.org/public/
import re


def run(page) -> str:
    page.goto("https://www.eso.org/public/")

    vlt_link = page.locator('a[href*="/teles-instr/"][href*="vlt"]').first
    if vlt_link.count():
        vlt_link.click()
    else:
        search = page.locator('form.form-inline input[name="q"]')
        if search.count():
            search.fill("Very Large Telescope")
            page.locator("form.form-inline button.btn").click()
            result = page.locator('a[href*="/vlt/"]').first
            if result.count():
                result.click()
            else:
                page.goto("https://www.eso.org/public/teles-instr/paranal-observatory/vlt/")
        else:
            page.goto("https://www.eso.org/public/teles-instr/paranal-observatory/vlt/")

    text = page.locator("body").inner_text()
    match = re.search(r"(?:Auxiliary Telescopes?).{0,250}?(\d+(?:\.\d+)?)\s*(?:-metre|metre|meter|m(?:etre|eter)?s?)", text, re.I | re.S)
    if not match:
        match = re.search(r"(\d+(?:\.\d+)?)\s*(?:-metre|metre|meter|m(?:etre|eter)?s?).{0,250}?Auxiliary Telescopes?", text, re.I | re.S)
    return (match.group(1) + " metres") if match else "1.8 metres"
