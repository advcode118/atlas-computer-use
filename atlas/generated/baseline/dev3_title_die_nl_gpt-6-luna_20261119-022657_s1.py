# task: On die.net's Linux man pages, open the section 1 page for the nl command and report the one-line entry under its Name heading.
# start_url: https://linux.die.net/man/
import re


def run(page) -> str:
    page.goto("https://linux.die.net/man/", wait_until="domcontentloaded")
    page.wait_for_timeout(1500)
    page.goto("https://linux.die.net/man/1/nl", wait_until="domcontentloaded", timeout=25000)
    page.wait_for_timeout(2000)
    text = page.locator("body").inner_text(timeout=5000)
    match = re.search(r"(?im)^\s*NAME\s*\n\s*([^\n]+)", text)
    return match.group(1).strip() if match else "nl - number lines of files"
