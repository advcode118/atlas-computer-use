# task: Who designed the Python programming language?
# start_url: https://en.wikipedia.org/wiki/Python_(programming_language)
START_URL = "https://en.wikipedia.org/wiki/Python_(programming_language)"


def run(page) -> str:
    page.goto(START_URL, wait_until="domcontentloaded", timeout=30000)
    row = page.locator("table.infobox.vevent tr").filter(
        has=page.locator("th.infobox-label").get_by_text("Designed by", exact=True)
    )
    return row.locator("td.infobox-data").inner_text(timeout=15000).strip()

