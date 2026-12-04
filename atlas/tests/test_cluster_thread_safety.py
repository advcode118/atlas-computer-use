"""Regression tests for host handling in concurrent clustering. Offline; no network or model calls."""
from __future__ import annotations

import threading
from concurrent.futures import ThreadPoolExecutor

from atlas import cluster


def _page(url: str, shape: str, skeleton: list[str], links: list[str] | None = None) -> dict:
    links = links or []
    return {
        "url": url,
        "status": 200,
        "shape": shape,
        "skeleton": skeleton,
        "network": [],
        "link_groups": ([{
            "sel": "nav.items a",
            "hrefs": links,
            "texts": ["Open"] * len(links),
            "pagination": [],
        }] if links else []),
    }


def _crawl(host: str, item_host: str | None = None) -> dict:
    item_host = item_host or host
    items = [f"https://{item_host}/items/{n}" for n in (1, 2, 3)]
    homes = [
        _page(f"https://{host}/", "home", ["html", "body", "main", "nav"], items)
        for _ in range(3)
    ]
    return {
        "site": host,
        "pages": homes + [
            _page(url, "item", ["html", "body", "main", "article"])
            for url in items
        ],
    }


def test_parallel_builds_keep_base_host_local(monkeypatch):
    """Synchronise two builds just after host initialisation; neither may affect the other's keys."""
    original_core = cluster.core
    barrier = threading.Barrier(2)
    local = threading.local()

    def synchronised_core(skel_sets, share=0.5):
        if not getattr(local, "synced", False):
            local.synced = True
            barrier.wait(timeout=5)
        return original_core(skel_sets, share)

    monkeypatch.setattr(cluster, "core", synchronised_core)
    before = cluster.BASE_HOST

    def repeatedly_build(host: str) -> list[dict]:
        return [cluster.build(_crawl(host)) for _ in range(4)]

    with ThreadPoolExecutor(max_workers=2) as pool:
        alpha_future = pool.submit(repeatedly_build, "alpha.test")
        beta_future = pool.submit(repeatedly_build, "beta.test")
        alpha_runs = alpha_future.result()
        beta_runs = beta_future.result()

    assert cluster.BASE_HOST == before
    for host, runs in (("alpha.test", alpha_runs), ("beta.test", beta_runs)):
        assert len(runs) == 4
        assert all(run == runs[0] for run in runs)
        templates = {t["id"]: t for t in runs[0]["templates"]}
        assert set(templates) == {"page", "items_item"}
        assert templates["page"]["patterns"] == ["/"]
        assert templates["items_item"]["patterns"] == ["/items/{n}"]
        assert all(
            "//" not in pattern
            for template in templates.values()
            for pattern in template["patterns"]
        )
        assert templates["items_item"]["examples"] == [
            f"https://{host}/items/{n}" for n in (1, 2, 3)
        ]
        connector, = runs[0]["connectors"]
        assert (connector["id"], connector["from"], connector["to"]) == ("C1", "page", "items_item")
        assert connector["share"] == 1.0 and connector["presence"] == 1.0


def test_cross_host_templates_matching_and_connectors_use_explicit_base_host():
    crawl = _crawl("alpha.test", item_host="cdn.alpha.test")
    built = cluster.build(crawl)
    templates = {t["id"]: t for t in built["templates"]}

    assert templates["items_item"]["patterns"] == ["//cdn.alpha.test/items/{n}"]
    item_url = "https://cdn.alpha.test/items/1"
    assert cluster.match(templates["items_item"], item_url, "alpha.test") == {"n": "1"}
    assert cluster.match(templates["items_item"], item_url) is None

    connector, = built["connectors"]
    assert (connector["from"], connector["to"]) == ("page", "items_item")
    assert connector["share"] == 1.0 and connector["presence"] == 1.0
