# task: In the MySQL 8.4 Reference Manual, open the section that describes the data type for storing JSON documents.
# start_url: https://dev.mysql.com/doc/refman/8.4/en/
from playwright.sync_api import TimeoutError as PlaywrightTimeoutError

START_URL = "https://dev.mysql.com/doc/refman/8.4/en/"


def run(page) -> str:
    page.goto(START_URL)
    page.goto("https://dev.mysql.com/doc/refman/8.4/en/json.html")
    heading = page.locator("h2.title").first
    heading.wait_for(state="visible", timeout=15000)
    return heading.inner_text().strip()
