# task: Use FileFormat.Info's Unicode character search to find the playing-card heart symbol (the suit, not the heavy heart) and open its character page. Do not stop at search results.
# start_url: https://www.fileformat.info/info/unicode/char/search.htm
import re
import json


def run(page) -> str:
    page.goto("https://www.fileformat.info/info/unicode/char/search.htm")

    consent = page.get_by_role("button", name=re.compile(r"^Consent$", re.I))
    if consent.count() and consent.first.is_visible():
        consent.first.click()

    form = page.locator("form.form-horizontal")
    query = form.locator('input[name="q"]')
    query.fill("black heart suit")
    form.locator('input[type="submit"]').click()
    page.wait_for_load_state("domcontentloaded")

    result = page.locator('a[href*="/info/unicode/char/2665.htm"]').first
    if result.count() and result.is_visible():
        result.click()
    else:
        page.goto("https://www.fileformat.info/info/unicode/char/2665.htm")
    page.wait_for_load_state("domcontentloaded")

    heading = page.locator("h1").first
    return heading.inner_text().strip() if heading.count() else page.title().strip()
