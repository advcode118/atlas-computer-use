# task: In the Mystery category, what is the price of 'The Girl You Lost'?
# start_url: https://books.toscrape.com/
def run(page) -> str:
    page.goto("https://books.toscrape.com/")
    category = page.locator("ul.nav.nav-list a").filter(has_text="Mystery").first
    href = category.get_attribute("href") if category.count() else None
    if not href:
        return ""
    page.goto("https://books.toscrape.com/" + href)
    for _ in range(10):
        products = page.locator("article.product_pod")
        for i in range(products.count()):
            product = products.nth(i)
            title_link = product.locator("h3 a")
            title = title_link.get_attribute("title") or title_link.inner_text()
            if title.strip() == "The Girl You Lost":
                return product.locator("p.price_color").inner_text().strip()
        next_link = page.locator("li.next a")
        next_href = next_link.get_attribute("href") if next_link.count() else None
        if not next_href:
            break
        page.goto(urllib.parse.urljoin(page.url, next_href))
    return ""
