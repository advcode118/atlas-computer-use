# task: In the MySQL 8.4 Reference Manual, open the section that describes the data type for storing JSON documents.
# start_url: https://dev.mysql.com/doc/refman/8.4/en/
from playwright.sync_api import TimeoutError as PlaywrightTimeoutError

def run(page) -> str:
    page.goto("https://dev.mysql.com/doc/refman/8.4/en/")
    page.goto("https://dev.mysql.com/doc/refman/8.4/en/json.html")
    heading = page.locator("h1.title")
    heading.wait_for()
    return heading.inner_text().strip()
