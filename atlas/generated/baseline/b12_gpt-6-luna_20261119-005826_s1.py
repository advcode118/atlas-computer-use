# task: How many stars is 'The Complete Maus (Maus #1-2)' rated? You can find it in the Sequential Art category.
# start_url: https://books.toscrape.com/
def run(page) -> str:
    page.goto("https://books.toscrape.com/")

    category_links = page.locator("ul.nav.nav-list a")
    category_url = None
    for i in range(category_links.count()):
        link = category_links.nth(i)
        if link.inner_text().strip() == "Sequential Art":
            category_url = link.get_attribute("href")
            break
    if not category_url:
        return ""

    page.goto(category_url)
    product_links = page.locator("article.product_pod h3 a")
    product_url = None
    for i in range(product_links.count()):
        link = product_links.nth(i)
        title = link.get_attribute("title") or link.inner_text().strip()
        if title == "The Complete Maus (Maus #1-2)":
            product_url = link.get_attribute("href")
            break
    if not product_url:
        return ""

    page.goto(product_url)
    rating = page.locator("p.star-rating").get_attribute("class") or ""
    for stars in ("One", "Two", "Three", "Four", "Five"):
        if stars in rating.split():
            return stars + " stars"
    return ""
