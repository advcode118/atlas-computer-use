# task: In Microsoft Learn's C# language reference, find the floating-point numeric types and report the precision listed for decimal.
# start_url: https://learn.microsoft.com/en-us/dotnet/csharp/
import re
from urllib.parse import urljoin

def run(page) -> str:
    page.goto('https://learn.microsoft.com/en-us/dotnet/csharp/')
    page.get_by_role('link', name='C# language reference', exact=True).first.click()
    target = page.locator('a[href*="floating-point-numeric-types"]').first
    if target.count() == 0:
        builtins = page.locator('a[href*="builtin-types/value-types"]').first
        if builtins.count():
            page.goto(urljoin(page.url, builtins.get_attribute('href')))
        else:
            page.goto('https://learn.microsoft.com/en-us/dotnet/csharp/language-reference/builtin-types/value-types')
        target = page.locator('a[href*="floating-point-numeric-types"]').first
    if target.count():
        page.goto(urljoin(page.url, target.get_attribute('href')))
    else:
        page.goto('https://learn.microsoft.com/en-us/dotnet/csharp/language-reference/builtin-types/floating-point-numeric-types')
    page.locator('table').first.wait_for()
    for table in page.locator('table').all():
        headers = [h.inner_text().strip().lower() for h in table.locator('thead th').all()]
        if not any('precision' in h for h in headers):
            continue
        index = next(i for i, h in enumerate(headers) if 'precision' in h)
        for row in table.locator('tbody tr').all():
            cells = row.locator('td').all()
            if cells and cells[0].inner_text().strip() == 'decimal':
                return cells[index].inner_text().strip()
    return ''
