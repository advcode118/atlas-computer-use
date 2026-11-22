# task: From the FFmpeg documentation index, open the documentation page for FFmpeg's command-line tool that inspects multimedia streams and prints information about them.
# start_url: https://ffmpeg.org/documentation.html
def run(page) -> str:
    page.goto('https://ffmpeg.org/documentation.html')
    page.locator('#command-line').get_by_role('link', name='ffprobe', exact=True).click()
    heading = page.locator('h1').first
    heading.wait_for(state='visible')
    return heading.inner_text().strip()

