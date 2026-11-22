# task: How many stars is 'The Complete Maus (Maus #1-2)' rated? You can find it in the Sequential Art category.
# start_url: https://books.toscrape.com/
def run(page) -> str:
    from urllib.parse import urljoin

    page.goto("https://books.toscrape.com/")

    category_url = None
    category_links = page.locator("ul.nav.nav-list a")
    for i in range(category_links.count()):
        link = category_links.nth(i)
        if link.inner_text().strip() == "Sequential Art":
            href = link.get_attribute("href")
            if href:
                category_url = urljoin(page.url, href)
            break
    if not category_url:
        return ""

    page.goto(category_url)
    while True:
        product_links = page.locator("article.product_pod h3 a")
        for i in range(product_links.count()):
            link = product_links.nth(i)
            title = link.get_attribute("title") or link.inner_text().strip()
            if title == "The Complete Maus (Maus #1-2)":
                href = link.get_attribute("href")
                if not href:
                    return ""
                page.goto(urljoin(page.url, href))
                rating = page.locator("div.col-sm-6.product_main p.star-rating")
                if rating.count() == 0:
                    return ""
                classes = (rating.first.get_attribute("class") or "").split()
                for stars in ("One", "Two", "Three", "Four", "Five"):
                    if stars in classes:
                        return stars + " stars"
                return ""

        next_link = page.locator("li.next a")
        if next_link.count() == 0:
            return ""
        href = next_link.first.get_attribute("href")
        if not href:
            return ""
        page.goto(urljoin(page.url, href))
