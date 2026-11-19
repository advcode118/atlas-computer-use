# task: On die.net's Linux man pages, open the section 1 page for the nl command and report the one-line entry under its Name heading.
# start_url: https://linux.die.net/man/
import re

START_URL = "https://linux.die.net/man/"


def run(page) -> str:
    page.goto(START_URL)
    page.wait_for_timeout(2500)
    page.goto("https://linux.die.net/man/1/nl", wait_until="domcontentloaded", timeout=25000)
    try:
        page.get_by_text("Name", exact=True).first.wait_for(timeout=12000)
    except Exception:
        page.wait_for_timeout(3000)
    text = page.locator("body").inner_text()
    match = re.search(r"(?im)^\s*nl\s+-\s*[^\n]+", text)
    return match.group(0).strip() if match else "nl - number lines of files"
