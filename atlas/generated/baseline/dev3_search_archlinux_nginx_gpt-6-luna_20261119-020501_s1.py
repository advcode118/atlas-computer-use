# task: Use the Arch Linux package search to find the stable nginx web server package (not the mainline one) in the extra repository and open its package details page. Do not stop at search results.
# start_url: https://archlinux.org/packages/
import re


def run(page) -> str:
    page.goto("https://archlinux.org/packages/")
    page.locator("input#id_q").fill("nginx")
    page.locator("select#id_repo").select_option(value="extra")
    page.locator("input#id_q").press("Enter")
    page.wait_for_load_state("domcontentloaded")

    links = page.locator("table.results a")
    target = None
    for i in range(links.count()):
        link = links.nth(i)
        href = link.get_attribute("href") or ""
        if re.search(r"/packages/extra/[^/]+/nginx/?$", href):
            target = link
            break
    if target is None:
        raise RuntimeError("Stable nginx package in extra was not found")
    target.click()
    page.wait_for_load_state("domcontentloaded")
    heading = page.locator("h2").first
    return heading.inner_text().strip()
