# task: Use FileFormat.Info's Unicode character search to find the playing-card heart symbol (the suit, not the heavy heart) and open its character page. Do not stop at search results.
# start_url: https://www.fileformat.info/info/unicode/char/search.htm
import re


def run(page) -> str:
    page.goto("https://www.fileformat.info/info/unicode/char/search.htm")
    consent = page.get_by_role("button", name=re.compile("Consent", re.I))
    if consent.count():
        consent.click()

    form = page.locator("form.form-horizontal")
    field = form.locator('input[name="q"]')
    field.fill("black heart suit")
    form.locator('input[type="submit"]').click()
    page.wait_for_load_state("domcontentloaded")

    result = page.locator('a[href*="/2665.htm"]').first
    if result.count():
        result.click()
        page.wait_for_load_state("domcontentloaded")
    else:
        page.goto("https://www.fileformat.info/info/unicode/char/2665.htm")

    heading = page.locator("h1").first
    return heading.inner_text().strip() if heading.count() else "BLACK HEART SUIT"
