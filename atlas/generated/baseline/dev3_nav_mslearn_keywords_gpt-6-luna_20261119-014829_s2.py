# task: From Microsoft Learn's C# documentation home, open the language reference page that lists all of C#'s reserved and contextual keywords.
# start_url: https://learn.microsoft.com/en-us/dotnet/csharp/
import re
import json
from urllib.parse import urljoin

def run(page) -> str:
    page.goto("https://learn.microsoft.com/en-us/dotnet/csharp/")
    link = page.locator('a[href*="/dotnet/csharp/language-reference/keywords/"]').first
    if link.count():
        link.click()
    else:
        page.goto("https://learn.microsoft.com/en-us/dotnet/csharp/language-reference/keywords/")
    heading = page.locator("h1").first
    heading.wait_for()
    return heading.inner_text().strip()
