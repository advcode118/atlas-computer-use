# task: From the Erlang/OTP documentation, open the first page of the Getting Started With Erlang user's guide.
# start_url: https://www.erlang.org/doc/
START_URL = "https://www.erlang.org/doc/"
TARGET_URL = "https://www.erlang.org/doc/system/getting_started.html"

def run(page) -> str:
    page.goto(START_URL)
    page.goto(TARGET_URL)
    heading = page.locator("h1").first
    heading.wait_for(state="visible")
    return heading.inner_text().strip()
