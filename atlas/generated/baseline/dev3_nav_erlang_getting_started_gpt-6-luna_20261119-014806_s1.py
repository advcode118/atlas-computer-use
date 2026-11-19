# task: From the Erlang/OTP documentation, open the first page of the Getting Started With Erlang user's guide.
# start_url: https://www.erlang.org/doc/
import re
import json
from urllib.parse import urljoin

def run(page) -> str:
    page.goto("https://www.erlang.org/doc/")
    link = page.locator("div#top-content a").filter(has_text="Getting Started With Erlang").first
    link.click()
    heading = page.locator("h1").first
    heading.wait_for()
    return heading.inner_text().strip()
