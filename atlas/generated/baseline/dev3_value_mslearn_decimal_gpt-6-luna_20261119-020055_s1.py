# task: In Microsoft Learn's C# language reference, find the floating-point numeric types and report the precision listed for decimal.
# start_url: https://learn.microsoft.com/en-us/dotnet/csharp/
import re


def run(page) -> str:
    page.goto("https://learn.microsoft.com/en-us/dotnet/csharp/")
    page.get_by_role("link", name="Built-in types", exact=True).first.click()
    page.get_by_role("link", name=re.compile("Floating-point numeric types", re.I)).first.click()
    page.locator("main").wait_for()
    for row in page.locator("main table tr").all():
        cells = [cell.inner_text().strip() for cell in row.locator("th, td").all()]
        if cells and any(re.search(r"\bdecimal\b", cell, re.I) for cell in cells):
            for cell in cells:
                if re.search(r"\b28\s*[-–—]\s*29\b", cell):
                    return cell
            text = " ".join(cells)
            match = re.search(r"28\s*[-–—]\s*29\s+significant digits", text, re.I)
            if match:
                return match.group(0)
    match = re.search(r"28\s*[-–—]\s*29\s+significant digits", page.locator("main").inner_text(), re.I)
    return match.group(0) if match else ""
