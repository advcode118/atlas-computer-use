# task: From Microsoft Learn's C# documentation home, open the language reference page that lists all of C#'s reserved and contextual keywords.
# start_url: https://learn.microsoft.com/en-us/dotnet/csharp/
def run(page) -> str:
    page.goto("https://learn.microsoft.com/en-us/dotnet/csharp/")
    page.locator('a[href="language-reference/"]').first.click()
    page.locator('a[href="keywords/"]').first.click()
    heading = page.locator("h1").first
    return heading.inner_text().strip() if heading else ""
