# task: On LetCode's practice workspace, open the table practice page and report the total shown at the bottom of the shopping list.
# start_url: https://letcode.in/test
import re


def run(page) -> str:
    page.goto("https://letcode.in/test")

    cards = page.locator("div.group.flex")
    target = None
    for i in range(cards.count()):
        card = cards.nth(i)
        text = card.inner_text()
        if re.search(r"\btable\b", text, re.I):
            link = card.locator("a.w-full.inline-flex").first
            if link.count():
                target = link
                break

    if target:
        target.click()
    else:
        page.goto("https://letcode.in/table")

    page.wait_for_load_state("domcontentloaded")
    body = page.locator("body").inner_text()

    # Prefer the total associated with the shopping list.
    shopping = re.search(r"shopping\s*list(.{0,3000})", body, re.I | re.S)
    text = shopping.group(1) if shopping else body
    match = re.search(r"total(?:\s+(?:price|amount|cost))?\s*:?\s*((?:[$€£₹]\s*)?\d[\d,.]*(?:\s*(?:[$€£₹]|USD|INR))?)", text, re.I)
    if match:
        return match.group(1).strip()

    # Fallback: return the value from a total-labelled line on the page.
    for line in body.splitlines():
        if re.search(r"\btotal\b", line, re.I):
            value = re.search(r"(?:[$€£₹]\s*)?\d[\d,.]*(?:\s*(?:[$€£₹]|USD|INR))?", line, re.I)
            if value:
                return value.group(0).strip()
    return body.strip()
