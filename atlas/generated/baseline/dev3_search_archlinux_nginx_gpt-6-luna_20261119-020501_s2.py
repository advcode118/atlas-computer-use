# task: Use the Arch Linux package search to find the stable nginx web server package (not the mainline one) in the extra repository and open its package details page. Do not stop at search results.
# start_url: https://archlinux.org/packages/
import re
from urllib.parse import urlparse


def run(page) -> str:
    page.goto("https://archlinux.org/packages/")

    repo_select = page.locator("select#id_repo")
    options = repo_select.locator("option").evaluate_all(
        "els => els.map(o => ({value: o.value, text: o.textContent.trim(), disabled: o.disabled}))"
    )
    candidates = [o for o in options if not o["disabled"]]
    repo = next(
        (o for o in candidates if o["value"].strip().lower() == "extra" or o["text"].strip().lower() == "extra"),
        None,
    )
    if repo is None:
        repo = next(
            (o for o in candidates if "extra" in (o["value"] + " " + o["text"]).lower()
             and "testing" not in (o["value"] + " " + o["text"]).lower()),
            None,
        )
    if repo is None:
        raise RuntimeError("The stable extra repository option was not found")

    page.locator("input#id_q").fill("nginx")
    repo_select.select_option(value=repo["value"])
    page.locator("input#id_q").press("Enter")
    page.wait_for_load_state("domcontentloaded")

    links = page.locator("table.results a")
    target = None
    for i in range(links.count()):
        link = links.nth(i)
        href = link.get_attribute("href") or ""
        path = urlparse(href).path.rstrip("/")
        parts = path.split("/")
        if len(parts) >= 5 and parts[-4] == "packages" and parts[-3] == "extra" and parts[-1] == "nginx":
            target = link
            break
    if target is None:
        raise RuntimeError("Stable nginx package in extra was not found")

    target.click()
    page.wait_for_load_state("domcontentloaded")
    heading = page.locator("h2").first
    return heading.inner_text().strip()
