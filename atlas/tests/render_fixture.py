"""Real Chromium proof over in-memory HTTP responses. No external requests."""
from atlas.compass.pagedoc import Page
from atlas.compass.pageweb import BrowserThread
from atlas.compass.rendered_table import capture_table


def render_fixture(url, html, headers=None):
    def visit(browser):
        context = browser.new_context(service_workers="block")
        try:
            context.route("**/*", lambda route: route.fulfill(content_type="text/html; charset=utf-8", body=html,
                                                              headers=headers)
                          if route.request.url == url else route.abort())
            tab = context.new_page()
            response = tab.goto(url)
            return capture_table(tab, response, url) or Page(url, url, 200, "text/html", html, rendered=True)
        finally:
            context.close()

    thread = BrowserThread.shared()
    try:
        return thread.run(visit)
    finally:
        thread.done()
