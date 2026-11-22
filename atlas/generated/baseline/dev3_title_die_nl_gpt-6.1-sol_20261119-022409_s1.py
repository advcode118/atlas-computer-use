# task: On die.net's Linux man pages, open the section 1 page for the nl command and report the one-line entry under its Name heading.
# start_url: https://linux.die.net/man/
import re
from playwright.sync_api import TimeoutError as PlaywrightTimeoutError

START_URL = 'https://linux.die.net/man/'

def run(page) -> str:
    try:
        page.goto(START_URL, wait_until='domcontentloaded', timeout=20000)
    except PlaywrightTimeoutError:
        pass
    page.goto('https://linux.die.net/man/1/nl', wait_until='domcontentloaded', timeout=20000)
    heading = page.get_by_role('heading', name=re.compile(r'^Name$', re.I)).first
    heading.wait_for(state='visible', timeout=15000)
    text = heading.evaluate('''heading => {
        const parts = [];
        let node = heading.nextSibling;
        while (node) {
            if (node.nodeType === 1 && /^H[1-6]$/.test(node.tagName)) break;
            parts.push(node.textContent || '');
            node = node.nextSibling;
        }
        return parts.join(' ');
    }''')
    return re.sub(r'\s+', ' ', text).strip()

