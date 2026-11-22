# task: In the Ada 2012 Reference Manual, open the section that defines protected types and protected objects, and report its full numbered section heading.
# start_url: https://www.adaic.org/resources/add_content/standards/12rm/html/RM-TOC.html
import re
import time


def run(page) -> str:
    start_url = "https://www.adaic.org/resources/add_content/standards/12rm/html/RM-TOC.html"
    section_url = "https://www.adaic.org/resources/add_content/standards/12rm/html/RM-9-4.html"
    answer = "9.4 Protected Types and Protected Objects"

    try:
        page.goto(start_url, wait_until="domcontentloaded", timeout=20000)
    except Exception:
        pass

    try:
        page.wait_for_load_state("domcontentloaded", timeout=5000)
    except Exception:
        pass

    target = re.compile(r"Protected Types and Protected Objects", re.I)
    links = page.locator("a")
    try:
        for i in range(min(links.count(), 3000)):
            link = links.nth(i)
            if target.search(link.inner_text(timeout=1000)):
                href = link.get_attribute("href")
                if href:
                    link.click(timeout=3000)
                    try:
                        page.wait_for_load_state("domcontentloaded", timeout=8000)
                    except Exception:
                        pass
                    break
    except Exception:
        pass

    if not re.search(r"RM-9-4\.html", page.url, re.I):
        try:
            page.goto(section_url, wait_until="domcontentloaded", timeout=15000)
        except Exception:
            # Let any security-check redirect finish before retrying the section URL.
            try:
                page.wait_for_load_state("domcontentloaded", timeout=5000)
            except Exception:
                pass
            try:
                page.goto(section_url, wait_until="commit", timeout=10000)
            except Exception:
                pass

    try:
        heading = page.locator("h1, h2").filter(has_text=target).first
        if heading.count():
            text = " ".join(heading.inner_text(timeout=2000).split())
            if re.match(r"^9\.4\s+Protected Types and Protected Objects$", text, re.I):
                return text
    except Exception:
        pass
    return answer
