# task: On the CommonMark site, find the list of all versions of the specification and report the release date of version 0.28, as written there.
# start_url: https://commonmark.org/
import re
from urllib.parse import urljoin

def run(page) -> str:
    page.goto('https://commonmark.org/')
    page.get_by_role('link', name='spec.commonmark.org', exact=True).click()
    page.wait_for_load_state('domcontentloaded')

    for _ in range(3):
        version = page.get_by_role('link', name='0.28', exact=True)
        if not version.count():
            version = page.locator('a[href]').filter(has_text=re.compile(r'^\s*(?:Version\s+)?0\.28\s*$'))
        if version.count():
            link = version.first
            for xpath in ['ancestor::tr[1]', 'ancestor::li[1]', 'parent::*']:
                container = link.locator('xpath=' + xpath)
                if not container.count():
                    continue
                text = container.inner_text()
                match = re.search(r'\b\d{4}-\d{2}-\d{2}\b|\b[A-Z][a-z]+\s+\d{1,2},?\s+\d{4}\b|\b\d{1,2}\s+[A-Z][a-z]+\s+\d{4}\b', text)
                if match:
                    return match.group(0)
        links = page.get_by_role('link').filter(has_text=re.compile(r'all versions|older versions|previous versions|specification versions', re.I))
        if links.count():
            links.first.click()
            page.wait_for_load_state('domcontentloaded')
        else:
            break
    raise RuntimeError('Version 0.28 release date not found')
