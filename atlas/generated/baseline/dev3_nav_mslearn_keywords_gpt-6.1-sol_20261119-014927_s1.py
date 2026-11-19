# task: From Microsoft Learn's C# documentation home, open the language reference page that lists all of C#'s reserved and contextual keywords.
# start_url: https://learn.microsoft.com/en-us/dotnet/csharp/
def run(page) -> str:
    page.goto('https://learn.microsoft.com/en-us/dotnet/csharp/')
    page.locator('div.justify-content-flex-start.display-flex a').filter(has_text='Keywords').first.click()
    heading = page.locator('main h1').first
    heading.wait_for(state='visible')
    return heading.inner_text().strip()

