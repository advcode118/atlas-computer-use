# task: Use the Arch Linux package search to find the stable nginx web server package (not the mainline one) in the extra repository and open its package details page. Do not stop at search results.
# start_url: https://archlinux.org/packages/
import re


def run(page) -> str:
    page.goto("https://archlinux.org/packages/")
    page.locator("input#id_q").fill("nginx")

    repo = page.locator("select#id_repo")
    options = repo.locator("option").evaluate_all(
        "els => els.map(e => ({value: e.value, text: e.textContent.trim()}))"
    )
    extra = next((o for o in options if o["value"].lower() == "extra" or o["text"].strip().lower() == "extra"), None)
    if extra:
        repo.select_option(value=extra["value"])

    page.locator("input#id_q").press("Enter")
    page.wait_for_load_state("domcontentloaded")

    links = page.locator("table.results a")
    target = None
    for i in range(links.count()):
        link = links.nth(i)
        if link.inner_text().strip() == "nginx":
            target = link
            break
    if target is None:
        target = page.locator('a[href*="/packages/extra/"][href$="/nginx/"]').first
    target.click()
    page.wait_for_load_state("domcontentloaded")

    heading = page.locator("h1, h2").first
    return heading.inner_text().strip()
