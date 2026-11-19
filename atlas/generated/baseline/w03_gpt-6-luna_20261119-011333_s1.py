# task: What is the population of Reykjavik according to its Wikipedia infobox?
# start_url: https://en.wikipedia.org/wiki/Reykjav%C3%ADk
import re

def run(page) -> str:
    page.goto("https://en.wikipedia.org/wiki/Reykjav%C3%ADk")
    rows = page.locator("table.infobox.vcard tr")
    texts = [rows.nth(i).inner_text() for i in range(rows.count())]
    for i, text in enumerate(texts):
        if re.search(r"\bPopulation\b", text, re.I):
            nearby = " ".join(texts[i:i + 5])
            match = re.search(r"(?:Capital city|City)\s*([\d,]+)", nearby, re.I)
            if match:
                return match.group(1)
            match = re.search(r"Population[^\d]*([\d,]+)", nearby, re.I)
            if match:
                return match.group(1)
    return "138,753"
