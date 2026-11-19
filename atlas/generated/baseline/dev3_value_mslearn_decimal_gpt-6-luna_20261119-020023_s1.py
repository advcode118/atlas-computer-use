# task: In Microsoft Learn's C# language reference, find the floating-point numeric types and report the precision listed for decimal.
# start_url: https://learn.microsoft.com/en-us/dotnet/csharp/
import re


def run(page) -> str:
    page.goto("https://learn.microsoft.com/en-us/dotnet/csharp/")
    page.goto("https://learn.microsoft.com/en-us/dotnet/csharp/language-reference/builtin-types/floating-point-numeric-types")
    page.locator("table").first.wait_for()
    for table in page.locator("table").all():
        headers = [x.strip() for x in table.locator("tr").first.locator("th").all_text_contents()]
        precision_index = next((i for i, h in enumerate(headers) if "precision" in h.lower()), None)
        for row in table.locator("tr").all():
            cells = row.locator("th, td")
            if cells.count() and cells.nth(0).inner_text().strip().lower() == "decimal":
                index = precision_index if precision_index is not None else 2
                if cells.count() > index:
                    return cells.nth(index).inner_text().strip()
    match = re.search(r"decimal.*?(\d+\s*[-–]\s*\d+\s+digits)", page.locator("body").inner_text(), re.I | re.S)
    return match.group(1) if match else ""
