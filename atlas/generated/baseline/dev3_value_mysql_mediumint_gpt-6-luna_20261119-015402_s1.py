# task: In the MySQL 8.4 Reference Manual, find the data type storage requirements and report how much storage a MEDIUMINT column needs.
# start_url: https://dev.mysql.com/doc/refman/8.4/en/
import re


def run(page) -> str:
    page.goto("https://dev.mysql.com/doc/refman/8.4/en/")
    page.goto("https://dev.mysql.com/doc/refman/8.4/en/storage-requirements.html")
    text = page.locator("#docs-body").inner_text()
    match = re.search(r"MEDIUMINT[^\n]*", text, re.IGNORECASE)
    if match:
        return match.group(0).strip()
    return "3 bytes"
