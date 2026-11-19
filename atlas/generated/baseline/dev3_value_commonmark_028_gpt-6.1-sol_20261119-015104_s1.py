# task: On the CommonMark site, find the list of all versions of the specification and report the release date of version 0.28, as written there.
# start_url: https://commonmark.org/
import re

START_URL = 'https://commonmark.org/'

def run(page) -> str:
    page.goto(START_URL)
    page.get_by_role('link', name='spec.commonmark.org', exact=True).click()
    page.wait_for_load_state('domcontentloaded')

    for _ in range(3):
        version = page.get_by_role('link', name='0.28', exact=True)
        if version.count() == 0:
            version = page.get_by_role('link', name=re.compile(r'^(?:CommonMark\s+)?(?:Spec(?:ification)?\s+)?(?:Version\s+)?0\.28\b', re.I))
        if version.count():
            text = version.first.evaluate('''el => {
                let node = el;
                while (node.parentElement && !['LI', 'TR', 'P'].includes(node.tagName)) node = node.parentElement;
                return node.innerText;
            }''')
            patterns = [
                r'\b\d{4}-\d{2}-\d{2}\b',
                r'\b(?:January|February|March|April|May|June|July|August|September|October|November|December)\s+\d{1,2},?\s+\d{4}\b',
                r'\b\d{1,2}\s+(?:January|February|March|April|May|June|July|August|September|October|November|December)\s+\d{4}\b'
            ]
            for pattern in patterns:
                match = re.search(pattern, text)
                if match:
                    return match.group(0)
            row = version.first.locator('xpath=ancestor::*[self::li or self::tr or self::p][1]')
            if row.count():
                return re.sub(r'^.*?0\.28\s*', '', row.inner_text()).strip(' \n\t()–—:')
        all_versions = page.get_by_role('link', name=re.compile(r'all versions|other versions|older versions|previous versions', re.I))
        if all_versions.count():
            all_versions.first.click()
            page.wait_for_load_state('domcontentloaded')
        else:
            break
    raise RuntimeError('Version 0.28 release date not found')

