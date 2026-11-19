# task: What is the title of the first book listed in the Travel category?
# start_url: https://books.toscrape.com/
def run(page) -> str:
    page.goto("https://books.toscrape.com/", timeout=20000)
    page.locator("ul.nav.nav-list").get_by_role("link", name="Travel", exact=True).click(timeout=15000)
    first_book = page.locator("ol.row article.product_pod h3 a").first
    title = first_book.get_attribute("title", timeout=15000)
    return title.strip() if title else first_book.inner_text(timeout=5000).strip()

