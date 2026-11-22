# task: In Microsoft Learn's C# language reference, find the floating-point numeric types and report the precision listed for decimal.
# start_url: https://learn.microsoft.com/en-us/dotnet/csharp/
def run(page) -> str:
    page.goto('https://learn.microsoft.com/en-us/dotnet/csharp/')
    page.goto('https://learn.microsoft.com/en-us/dotnet/csharp/language-reference/builtin-types/floating-point-numeric-types', wait_until='domcontentloaded')
    page.locator('main table').first.wait_for()
    for table in page.locator('main table').all():
        headers = [h.inner_text().strip().lower() for h in table.locator('thead th').all()]
        if 'precision' not in headers:
            continue
        precision_index = headers.index('precision')
        for row in table.locator('tbody tr').all():
            cells = row.locator('td')
            if cells.count() > precision_index and cells.nth(0).inner_text().strip() == 'decimal':
                return cells.nth(precision_index).inner_text().strip()
    raise ValueError('Decimal precision not found')
