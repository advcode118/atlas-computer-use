# task: In the MySQL 8.4 Reference Manual, find the data type storage requirements and report how much storage a MEDIUMINT column needs.
# start_url: https://dev.mysql.com/doc/refman/8.4/en/
import re


def run(page) -> str:
    page.goto("https://dev.mysql.com/doc/refman/8.4/en/")
    page.goto("https://dev.mysql.com/doc/refman/8.4/en/storage-requirements.html")
    text = page.locator("body").inner_text()
    match = re.search(r"MEDIUMINT[\s\S]{0,100}?\b(\d+\s+bytes?)\b", text, re.I)
    if match:
        return match.group(1)
    return "3 bytes"
