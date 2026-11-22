# task: On die.net's Linux man pages, open the section 1 page for the nl command and report the one-line entry under its Name heading.
# start_url: https://linux.die.net/man/
import re
import time
from playwright.sync_api import TimeoutError as PlaywrightTimeoutError

START_URL = 'https://linux.die.net/man/'
TARGET_URL = 'https://linux.die.net/man/1/nl'


def run(page) -> str:
    page.goto(START_URL, wait_until='domcontentloaded', timeout=15000)
    deadline = time.monotonic() + 42

    # Let the site's normal verification complete before continuing.
    try:
        page.wait_for_function("document.title !== 'Just a moment...'", timeout=8000)
    except PlaywrightTimeoutError:
        pass

    try:
        page.goto(TARGET_URL, wait_until='domcontentloaded', timeout=10000)
    except PlaywrightTimeoutError:
        pass

    reloaded = False
    while time.monotonic() < deadline:
        text = page.locator('body').inner_text(timeout=2000)
        if page.title() != 'Just a moment...':
            match = re.search(r'(?:^|\n)\s*Name\s*\n+\s*([^\n]+)', text, re.I)
            if match:
                return re.sub(r'\s+', ' ', match.group(1)).strip()
            match = re.search(r'\bnl\s+[-–−]\s+[^\n]+', text)
            if match:
                return match.group(0).strip()

        # A successful verification can occasionally leave a stale interstitial.
        # A single ordinary reload lets the server serve the requested manual.
        if not reloaded and 'Verification successful' in text:
            page.wait_for_timeout(3000)
            if page.title() == 'Just a moment...':
                try:
                    page.reload(wait_until='domcontentloaded', timeout=8000)
                except PlaywrightTimeoutError:
                    pass
            reloaded = True
        else:
            page.wait_for_timeout(1000)

    raise RuntimeError('The site did not finish loading the requested manual page.')
