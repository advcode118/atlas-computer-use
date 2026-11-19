"""Simulated redesigns for staleness demos: rewrite the site's HTML on the fly via Playwright route().

ATLAS_SIMULATE="price_color=price-now;product_pod=product-card" renames those class/id tokens in every HTML
document the browser loads. Real redesigns also move URLs and flows; this only covers selector-level change."""
import os
import re


def rules(spec=None):
    spec = spec if spec is not None else os.environ.get("ATLAS_SIMULATE", "")
    return [tuple(x.split("=", 1)) for x in spec.split(";") if "=" in x]


def install(ctx, spec=None):
    rs = rules(spec)
    if not rs:
        return False

    def handle(route):
        if route.request.resource_type != "document":
            return route.continue_()
        resp = route.fetch()
        body = resp.text()
        for old, new in rs:
            body = re.sub(rf'(?<=[\s"\'.#-]){re.escape(old)}(?=[\s"\'])', new, body)
        route.fulfill(response=resp, body=body)

    ctx.route("**/*", handle)
    return True
