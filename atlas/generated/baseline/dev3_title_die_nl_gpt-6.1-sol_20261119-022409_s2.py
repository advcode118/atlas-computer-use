# task: On die.net's Linux man pages, open the section 1 page for the nl command and report the one-line entry under its Name heading.
# start_url: https://linux.die.net/man/
import re
import time
from playwright.sync_api import TimeoutError as PlaywrightTimeoutError

START_URL = 'https://linux.die.net/man/'

def run(page) -> str:
    started = time.monotonic()
    try:
        page.goto(START_URL, wait_until='domcontentloaded', timeout=12000)
    except PlaywrightTimeoutError:
        pass

    # Allow the site's automatic security verification to finish normally.
    try:
        page.wait_for_function("document.title !== 'Just a moment...'", timeout=10000)
    except PlaywrightTimeoutError:
        pass

    try:
        page.goto('https://linux.die.net/man/1/nl', wait_until='domcontentloaded', timeout=12000)
    except PlaywrightTimeoutError:
        pass

    remaining = max(1000, int((57 - (time.monotonic() - started)) * 1000))
    page.wait_for_function(
        """() => Array.from(document.querySelectorAll('h1,h2,h3,h4,b,strong'))
            .some(el => /^name$/i.test(el.textContent.trim()))
            && /nl\\s+[-–]\\s+number/.test(document.body.innerText)""",
        timeout=remaining
    )

    text = page.locator('body').inner_text()
    match = re.search(r'(?:^|\n)\s*Name\s*\n+\s*(.+)', text, re.I)
    if match:
        return re.sub(r'\s+', ' ', match.group(1)).strip()
    match = re.search(r'\bnl\s+[-–]\s+number[^\n]*', text)
    if match:
        return re.sub(r'\s+', ' ', match.group(0)).strip()
    raise ValueError('The Name entry was not found on the manual page.')
