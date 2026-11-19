# task: Use the Arch Linux package search to find the stable nginx web server package (not the mainline one) in the extra repository and open its package details page. Do not stop at search results.
# start_url: https://archlinux.org/packages/
import re

def run(page) -> str:
    page.goto('https://archlinux.org/packages/')
    page.locator('#id_q').fill('nginx')
    page.locator('#id_repo').select_option(label='Extra')
    page.locator('#pkg-search input[type="submit"]').click()
    page.locator('table.results').get_by_role('link', name='nginx', exact=True).click()
    heading = page.locator('#pkgdetails h2').first
    heading.wait_for()
    return heading.inner_text().strip()

