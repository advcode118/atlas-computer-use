"""Exercise real streamable HTTP, fresh Chromium contexts and tenant-scoped receipts on loopback."""
import asyncio
import json
import os
import secrets
import sqlite3
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from contextlib import ExitStack, closing, contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from types import SimpleNamespace
from urllib.parse import urljoin

import httpx
import httpx2
import pytest
from mcp import Client
from mcp.client.streamable_http import streamable_http_client
from playwright.async_api import async_playwright
from playwright.sync_api import Error as PlaywrightError
from playwright.sync_api import sync_playwright
from render_fixture import render_fixture

from atlas.compass import Compass, NavigationRouter
from atlas.compass.capabilities import resolve_task
from atlas.compass.journey_client import navigate_or_browse
from atlas.compass.journeys import RouteGoal, Visit, parse_dynamic_pages, parse_journeys
from atlas.compass.layout_store import WORKFLOW_TTL_SECONDS, LayoutStore, SharedPath
from atlas.compass.memory_store import MemoryStore
from atlas.compass.private_traces import PrivateTraces
from atlas.compass.verified_e2e import _verified_visit, exercise, serving
from atlas.compass.verified_mcp import VerifiedTools, build_verified_app, tenant_id
from atlas.compass.verified_server import _navigation, configured_app, curate
from atlas.compass.workflows import Workflow, verify_and_publish
from eval.real_web_bench import browser_navigate, grade


class Layouts:
    def __init__(self):
        self.entries = {}
        self.checks = []

    def learn(self, url, field, headers):
        self.entries[url, field] = headers

    def lookup(self, url, field):
        return self.entries.get((url, field))

    def record_check(self, url, field, headers, ok):
        assert self.lookup(url, field) == headers
        self.checks.append(ok)

    def close(self):
        pass


@pytest.fixture
def catalog():
    visits = []

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            if self.path != "/items":
                self.send_error(404)
                return
            visits.append(self.path)
            price = 10 + len(visits)
            self.send_response(200)
            self.send_header("Content-Type", "text/html")
            self.end_headers()
            self.wfile.write(("<table><tr><th>Name</th><th>Price</th></tr>"
                              f"<tr><td>Blue Widget</td><td>${price}</td></tr>"
                              f"<tr><td>Green Widget</td><td>${price + 10}</td></tr></table>").encode())

    with ThreadingHTTPServer(("127.0.0.1", 0), Handler) as server:
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            yield f"http://127.0.0.1:{server.server_port}/items", visits
        finally:
            server.shutdown()
            thread.join(timeout=3)


def tenant(tmp_path, token, url, *, layouts=None, public_layouts=None, **options):
    owner = tenant_id(token)
    if layouts is None:
        layouts = LayoutStore(str(tmp_path / "layouts.sqlite"), owner, public_layouts=public_layouts)
    return VerifiedTools(layouts, PrivateTraces(owner, local=MemoryStore(tmp_path / "test.db")),
                         urls=frozenset({url}), allow_local=True, **options)


@contextmanager
def local_journey():
    requests = []
    pages = {"/": '<a href="/shop">Store</a>', "/shop": '<a href="/list">Catalog</a>',
             "/list": "<h1>Products</h1><p>Widget $10</p>"}

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def do_GET(self):
            requests.append(self.path)
            if self.path not in pages:
                self.send_error(404)
                return
            if pages[self.path] == "redirect":
                self.send_response(302)
                self.send_header("Location", "/other")
                self.end_headers()
                return
            self.send_response(200)
            self.send_header("Content-Type", "text/html")
            self.end_headers()
            body = pages[self.path]
            self.wfile.write((body() if callable(body) else body).encode())

    with ThreadingHTTPServer(("127.0.0.1", 0), Handler) as server:
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            base = f"http://127.0.0.1:{server.server_port}"
            urls = frozenset(base + path for path in pages)
            raw = json.dumps({"shop": [{"url": base + "/", "link": ["Store"]},
                                       {"url": base + "/shop", "link": ["Catalog", "Browse"]},
                                       {"url": base + "/list", "heading": ["Products"]}]})
            yield urls, parse_journeys(raw, urls), pages, requests
        finally:
            server.shutdown()
            thread.join(timeout=3)


def test_workflow_policy_requires_explicit_static_public_siblings(tmp_path, monkeypatch):
    start = "https://packages.example.org/"
    spec = {"start": start, "via": [start + "catalog"], "kind": "release", "subjects": ["alpha", "beta"]}
    catalog = {start + path: "public_navigation" for path in ("", "catalog", "project/alpha/", "project/beta/")}
    env = {"COMPASS_TOKEN_DIGESTS": tenant_id("one"), "COMPASS_LEARN_JOURNEYS": "1",
           "COMPASS_STATE_DIR": str(tmp_path), "COMPASS_CATALOG": json.dumps(catalog),
           "COMPASS_PUBLIC_WORKFLOWS": json.dumps({"packages": spec})}
    workflow = _navigation(env)[3]["packages"]
    assert curate(env, "status", "packages") == {"version": 0, "status": "absent"}
    with pytest.raises(ValueError, match="candidate"):
        curate(env, "publish", "packages")
    with pytest.raises(ValueError, match="one consenting"):
        curate({**env, "COMPASS_TOKEN_DIGESTS": tenant_id("one") + " " + tenant_id("two")}, "publish", "packages")
    with serving(configured_app(env, layout_factory=LayoutStore)):
        pass
    for value in (None, ["Name", "Price"]):
        with pytest.raises(ValueError, match="approvals"):
            _navigation({**env, "COMPASS_CATALOG": json.dumps({**catalog, start + "catalog": value})})
    for extra in ("https://other.example.org/menu", start + "account", start + "checkout", start + "x?q=1"):
        with pytest.raises(ValueError):
            _navigation({**env, "COMPASS_CATALOG": json.dumps({**catalog, extra: "public_navigation"}),
                         "COMPASS_PUBLIC_WORKFLOWS": json.dumps({"packages": {**spec, "via": [extra]}})})
    dynamic = {start + "catalog": {"ready_heading": "Products", "resources": []}}
    with pytest.raises(ValueError, match="approvals"):
        _navigation({**env, "COMPASS_DYNAMIC_PAGES": json.dumps(dynamic)})
    for change in ({"subjects": ["alpha"]}, {"subjects": ["alpha", "Alpha"]}, {"kind": "page"},
                   {"via": [start + "project/beta/"]}):
        with pytest.raises(ValueError):
            _navigation({**env, "COMPASS_PUBLIC_WORKFLOWS": json.dumps({"packages": {**spec, **change}})})
    narrower = {**spec, "via": []}
    assert _navigation({**env, "COMPASS_PUBLIC_WORKFLOWS": json.dumps({"packages": narrower})})[3][
        "packages"].policy != workflow.policy
    key = workflow.goals[0].key
    marks = (secrets.token_hex(64),)
    with closing(LayoutStore(str(tmp_path / "layouts.sqlite"), tenant_id("one"),
                             public_workflows=[workflow.policy])) as store:
        assert store.remember_path(key, None, marks)
        with pytest.raises(ValueError, match="candidate"):
            curate(env, "publish", "packages")
        assert store.remember_path(key, marks, marks, candidate=workflow.policy)
    monkeypatch.setattr("atlas.compass.workflows.trace_route",
                        lambda goal, *_args, **_kwargs: Visit(goal.capability.target, "fresh"))
    assert curate(env, "publish", "packages")["version"] == 1
    assert curate(env, "status", "packages")["status"] == "active"
    with pytest.raises(ValueError, match="version"):
        curate(env, "retire", "packages", 2)
    assert curate(env, "retire", "packages", 1)["status"] == "retired"


@pytest.fixture(params=["sqlite", "postgres"] if os.getenv("ATLAS_TEST_PG_URL") else ["sqlite"])
def workflow_database(request, tmp_path):
    return os.environ["ATLAS_TEST_PG_URL"] if request.param == "postgres" else str(tmp_path / "workflow.sqlite")


def test_public_workflow_versions_serialize_checks_and_revoke_old_walks(workflow_database, monkeypatch):
    database = workflow_database
    policy, key = secrets.token_hex(32), secrets.token_hex(32)
    path = SharedPath(policy, 1, (secrets.token_hex(64),))
    with ExitStack() as stack:
        a, b = [stack.enter_context(closing(LayoutStore(database, who, public_workflows=[policy])))
                for who in ("source", "consumer")]
        with closing(LayoutStore(database, "other")) as other:
            assert a.remember_path(key, None, path.marks, candidate=policy)
            previous = a.workflow_status(policy)
            assert a.publish_verified_path(path, key, previous)
            assert not a.publish_verified_path(path, key, previous)
            assert other.shared_path(policy) is None and not other.record_workflow_check(path, True)
            assert not other.retire_workflow(policy, 1)
        assert b.shared_path(policy) == path and b.learned_path(key) is None
        assert b.record_workflow_check(path, False)
        assert b.record_workflow_check(path, None)
        assert a.workflow_status(policy)["consecutive_failures"] == 1
        assert a.record_workflow_check(path, True)
        assert b.workflow_status(policy)["consecutive_failures"] == 0
        before = a.workflow_status(policy)
        with ThreadPoolExecutor(max_workers=2) as pool:
            results = list(pool.map(lambda store: store.record_workflow_check(path, False), [a, b, a, b]))
        assert sum(results) == 3
        assert b.shared_path(policy) is None
        new = SharedPath(policy, 2, path.marks)
        assert not a.publish_verified_path(new, key, before)
        assert a.publish_verified_path(new, key, a.workflow_status(policy))
        assert not b.record_workflow_check(path, False) and not b.retire_workflow(policy, 1)
        assert b.shared_path(policy) == new
        now = time.time()
        monkeypatch.setattr("atlas.compass.layout_store._now", lambda: now + WORKFLOW_TTL_SECONDS + 1)
        assert not b.record_workflow_check(new, True)
        assert b.workflow_status(policy)["status"] == "expired" and not b.shared_path(policy)
        assert b.retire_workflow(policy, 2)
        assert a.learned_path(key) == path.marks
        assert a.remember_path(key, path.marks, (secrets.token_hex(64),))
        assert not a.workflow_candidate(policy, key)
        assert not a.publish_verified_path(SharedPath(policy, 3, path.marks), key, a.workflow_status(policy))


def test_curated_workflow_cross_tenant_sibling_over_mcp(workflow_database):
    db = workflow_database
    with local_journey() as (catalog, _, pages, requests):
        start = min(catalog, key=len)
        subjects = ("alpha", "beta", "comet", "delta")
        pages["/"] = '<a href="/shop">Registry</a><a href="/list">News</a>'
        pages["/shop"] = "".join(f'<a href="/project/{s}/">{s}</a>' for s in subjects)
        pages.update({f"/project/{s}/": f"<h1>{s} 1.2.3</h1>" for s in subjects})
        urls = frozenset(start + path[1:] for path in pages)
        goals = tuple(RouteGoal(start, s, resolve_task("Find the version of " + s, start, urls)) for s in subjects)
        workflow = Workflow(goals[:3], frozenset({start + "shop"}))
        policy, key = workflow.policy, goals[0].key
        source, reader, private = (secrets.token_urlsafe(32) for _ in range(3))

        def tenant(token, opt_in=True):
            owner = tenant_id(token)
            memory = LayoutStore(db, owner, public_workflows=[policy] if opt_in else [])
            return VerifiedTools(memory, PrivateTraces(owner, local=MemoryStore(":memory:")),
                                 urls=urls, allow_local=True, learn_journeys=True,
                                 workflows=(workflow,) if opt_in else ())

        with closing(tenant(secrets.token_urlsafe(32))) as automatic:
            original = pages["/"]
            pages["/"] = original.replace("Registry", "Packages")
            assert automatic.run("Find the version of alpha", start)["navigation"] == "learned"
            requests.clear()
            assert not verify_and_publish(automatic.layouts, workflow, allow_local=True)
            assert not requests
            pages["/"] = original

        with closing(tenant(source)) as first:
            select = first.run("Find the version of alpha", start)
            choice = next(link for link in select["links"] if link["label"] == "Registry")
            assert first.follow_link(select["journey_id"], choice["ref"])["navigation"] == "learned"
            assert first.layouts.shared_path(policy) is None
            pages["/project/beta/"] = "<h1>alpha 9.9.9</h1>"
            assert not verify_and_publish(first.layouts, workflow, allow_local=True)
            assert first.layouts.shared_path(policy) is None
            pages["/project/beta/"] = "<h1>beta 3.0.0</h1>"
            requests.clear()
            assert verify_and_publish(first.layouts, workflow, allow_local=True)
            assert requests == ["/", "/shop", "/project/alpha/", "/", "/shop", "/project/beta/"]
            assert first.run("Find the version of beta", start)["navigation"] == "matched"

        consumer = tenant(reader)
        tenants = {tenant_id(reader): consumer, tenant_id(private): tenant(private, False)}

        async def run(endpoint):
            async with httpx2.AsyncClient(headers={"Authorization": f"Bearer {reader}"}) as http:
                async with Client(streamable_http_client(endpoint, http_client=http), cache=None) as client:
                    fallbacks = []

                    async def browse(task, url):
                        fallbacks.append((task, url))
                        return "browser"

                    compass = Compass(client, browse=browse)
                    task = "What is the current comet version?"
                    for version in ("3.4.5", "3.4.6"):
                        pages["/project/comet/"] = f"<h1>comet {version}</h1>"
                        requests.clear()
                        result = await compass.run(task, start)
                        assert result["navigation"] == "shared" and result["untrusted_text"] == "comet " + version
                        assert requests == ["/", "/shop", "/project/comet/"]
                        assert "answer" not in result and "alpha" not in str(result)
                    assert not fallbacks and consumer.layouts.learned_path(key) is None
                    assert consumer.run("Find the version of delta", start)["status"] == "choose"
                    assert tenants[tenant_id(private)].run(task, start)["status"] == "choose"
                    original = pages["/"]
                    published = consumer.layouts.shared_path(policy)
                    pages["/"] = '<a href="/shop">Directory</a>'
                    confirmations = []

                    async def confirm(links, rename):
                        assert rename and len(links) == 1 and links[0]["url"] == start + "shop"
                        confirmations.append(links[0]["ref"])
                        if len(confirmations) == 2:
                            pages["/"] = '<a href="/shop">Changed again</a>'
                        return links[0]["ref"]

                    repair = Compass(client, choose=confirm, browse=browse)
                    requests.clear()
                    assert (await repair.run(task, start))["navigation"] == "shared_repaired"
                    assert requests == ["/", "/", "/shop", "/project/comet/"]
                    assert await repair.run(task, start) == "browser"
                    assert len(confirmations) == 2 and consumer.layouts.shared_path(policy) == published
                    assert consumer.layouts.learned_path(key) is None
                    pages["/"] = original
                    assert (await compass.run(task, start))["navigation"] == "shared"
                    pages["/project/comet/"] = "<h1>comet 3.4.7</h1>Welcome back"
                    assert await compass.run(task, start) == "browser"
                    pages["/project/comet/"] = "redirect"
                    assert await compass.run(task, start) == "browser"
                    assert consumer.layouts.workflow_status(policy)["unavailable"] == 2
                    pages["/project/comet/"] = "<h1>wrong 3.4.7</h1>"
                    assert await compass.run(task, start) == "browser"
                    pages["/"] = '<a href="/shop">Renamed</a>'
                    pending = consumer.run(task, start)
                    assert pending["navigation"] == "confirm_change"
                    pages["/"] = '<a href="/list">Registry</a>'
                    assert await compass.run(task, start) == "browser"
                    requests.clear()
                    assert consumer.follow_link(pending["journey_id"], pending["links"][0]["ref"])["status"] == "unsure"
                    assert not requests
                    assert fallbacks == [(task, start)] * 5
                    status = consumer.layouts.workflow_status(policy)
                    assert status["status"] == "retired" and status["successes"] == 3 and status["failures"] == 5

        with serving(build_verified_app(tenants)) as endpoint:
            asyncio.run(run(endpoint))
        with closing(tenant(source)) as first:
            assert first.layouts.learned_path(key) and not first.layouts.shared_path(policy)
        if db.endswith(".sqlite"):
            with closing(sqlite3.connect(db)) as conn:
                rows = conn.execute("SELECT * FROM compass_public_workflows").fetchall()
                assert len(rows) == 1 and all(s not in str(rows) for s in (
                    "Registry", "comet", "alpha", "3.4.5", start, source, reader, tenant_id(source), tenant_id(reader)))


def test_cold_directory_is_a_hint_only_and_competing_categories_need_a_choice():
    with local_journey() as (catalog, _, pages, requests):
        start = min(catalog, key=len)
        pages.update({"/": '<a href="/list">Featured items</a><a href="/shop">Lighting catalog</a>',
                      "/shop": '<a href="/items/lamp">Lamp</a>',
                      "/items/lamp": "<h1>Desk</h1>Wrong product"})
        urls = frozenset(start + path[1:] for path in pages)
        owner = tenant_id("shopper")
        with closing(VerifiedTools(LayoutStore(":memory:", owner), PrivateTraces(owner, local=MemoryStore(":memory:")),
                                   urls=urls, allow_local=True, learn_journeys=True)) as tools:
            task = "Open the product page for Lamp"
            assert tools.run(task, start)["status"] == "choose" and requests == ["/"]
            pages["/"] = pages["/"].replace("Featured items", "Special offers")
            assert tools.run(task, start)["status"] == "unsure"
            assert requests[1:] == ["/", "/shop", "/items/lamp"]
            pages["/items/lamp"] = "<h1>Lamp</h1>New stock"
            assert tools.run(task, start)["navigation"] == "learned"


def test_task_client_reuses_one_capability_for_reworded_and_unseen_targets_over_mcp(tmp_path):
    token = secrets.token_urlsafe(32)
    owner = tenant_id(token)
    db = tmp_path / "private.sqlite"
    with local_journey() as (catalog_urls, _, pages, requests):
        start = min(catalog_urls, key=len)
        pages.update({
            "/": '<a href="/packages">Registry</a>',
            "/packages": '<a href="/project/numpy/">NumPy</a><a href="/project/pandas/">Pandas</a>',
            "/project/numpy/": "<h1>NumPy 2.3.1</h1>" + "Long README" * 600,
            "/project/pandas/": "<h1>Pandas 3.0.0</h1>New build",
        })
        urls = frozenset(start + path[1:] for path in pages)

        def server():
            tools = VerifiedTools(LayoutStore(str(db), owner), PrivateTraces(owner, local=MemoryStore(":memory:")),
                                  urls=urls, allow_local=True, learn_journeys=True)
            return serving(build_verified_app({owner: tools}))

        async def run(endpoint, task):
            async with httpx2.AsyncClient(headers={"Authorization": f"Bearer {token}"}) as http:
                async with Client(streamable_http_client(endpoint, http_client=http), cache=None) as client:
                    return await Compass(client).run(task=task, start_url=start)

        with server() as endpoint:
            cold = asyncio.run(run(endpoint, "Find the latest stable release of NumPy"))
            assert cold["navigation"] == "learned" and cold["untrusted_heading"] == "NumPy 2.3.1"
            assert cold["scope"] == "heading" and cold["untrusted_text"] == "NumPy 2.3.1"
            assert "answer" not in cold and cold["steps"] == 3
        pages["/project/numpy/"] = "<h1>NumPy 2.4.0</h1>Changed build"
        pages["/packages"] = '<a href="/project/pandas/">Pandas</a><a href="/project/numpy/">NumPy</a>'
        with server() as endpoint:
            repeat = asyncio.run(run(endpoint, "What is the current numpy version?"))
            assert repeat["navigation"] == "matched" and "2.4.0" in repeat["untrusted_text"]
            requests.clear()
            sibling = asyncio.run(run(endpoint, "Show me the latest version of pandas"))
            assert sibling["navigation"] == "matched" and sibling["capability"] == "release"
            assert sibling["url"] == start + "project/pandas/" and "3.0.0" in sibling["untrusted_text"]
            assert requests == ["/", "/packages", "/project/pandas/"]
            assert "NumPy" not in str(sibling) and "answer" not in sibling
        assert not any(value in db.read_bytes() for value in
                       (b"numpy", b"pandas", b"NumPy", b"2.3.1", b"2.4.0", b"New build", b"Registry"))


def test_generic_task_infers_new_catalog_family_and_retires_only_confirmed_drift(tmp_path):
    with local_journey() as (catalog_urls, _, pages, requests):
        start = min(catalog_urls, key=len)
        pages.update({"/": '<a href="/shop">Atlas</a>',
                      "/shop": '<a href="/cities/rome">Rome</a><a href="/cities/milan">Milan</a>',
                      "/cities/rome": "<h1>Rome</h1>Today in Rome",
                      "/cities/milan": "<h1>Milan</h1>Today in Milan"})
        urls = frozenset(start + path[1:] for path in pages)

        def agent(owner):
            return VerifiedTools(LayoutStore(str(tmp_path / "tasks.sqlite"), owner),
                                 PrivateTraces(owner, local=MemoryStore(":memory:")),
                                 urls=urls, allow_local=True, learn_journeys=True)

        a, b = agent(tenant_id("alice")), agent(tenant_id("bob"))
        try:
            assert a.run("Open Rome", start)["navigation"] == "learned"
            assert a.run("Visit Milan", start)["navigation"] == "matched"
            assert b.run("Go to Milan", start)["navigation"] == "learned"
            pages["/cities/milan"] = "<h1>Rome</h1>Wrong city"
            assert a.run("Open Milan", start)["status"] == "unsure"
            assert a.run("Visit Rome", start)["navigation"] == "matched"
            for _ in range(2):
                assert "navigation" not in a.run("Open Milan", start)
            pages["/cities/milan"] = "redirect"
            assert a.run("Open Milan", start)["status"] == "unsure"
            pages["/cities/milan"] = "<h1>Milan</h1>Your feed"
            assert a.run("Open Milan", start)["status"] == "unsure"
            pages["/cities/milan"] = "<h1>Milan</h1><h1>Another heading</h1>"
            assert a.run("Open Milan", start)["navigation"] == "retired"
            pages["/cities/milan"] = "<h1>Milan</h1>Restored"
            assert a.run("Open Milan", start)["navigation"] == "learned"
            assert b.run("Open Milan", start)["navigation"] == "matched"
            pages["/shop"] = '<a href="/cities/rome">Milan</a><a href="/cities/milan">Milan details</a>'
            requests.clear()
            assert a.run("Open Milan", start)["status"] == "unsure"
            assert requests == ["/", "/shop"]
        finally:
            a.close()
            b.close()


def test_task_client_repairs_one_step_and_falls_back_on_conflicting_identity():
    token = secrets.token_urlsafe(32)
    owner = tenant_id(token)
    with local_journey() as (catalog_urls, _, pages, requests):
        start = min(catalog_urls, key=len)
        pages.update({"/": '<a href="/shop">Library</a>',
                      "/shop": '<a href="/docs/alpha">Alpha</a><a href="/docs/beta">Beta</a>',
                      "/docs/alpha": "<h1>Alpha documentation</h1>Intro",
                      "/docs/beta": "<h1>Beta docs</h1>Getting started"})
        urls = frozenset(start + path[1:] for path in pages)
        tools = VerifiedTools(LayoutStore(":memory:", owner), PrivateTraces(owner, local=MemoryStore(":memory:")),
                              urls=urls, allow_local=True, learn_journeys=True)
        repairs, fallbacks = [], []

        async def approve(options, rename):
            repairs.append((rename, options[0]["label"]))
            return options[0]["ref"]

        async def browse(task, url):
            fallbacks.append((task, url))
            return "browser result"

        async def exercise_tasks(endpoint):
            async with httpx2.AsyncClient(headers={"Authorization": f"Bearer {token}"}) as http:
                async with Client(streamable_http_client(endpoint, http_client=http), cache=None) as client:
                    compass = Compass(client, choose=approve, browse=browse)
                    assert (await compass.run("Read Alpha documentation", start))["navigation"] == "learned"
                    pages["/"] = '<a href="/shop">Resources</a>'
                    requests.clear()
                    assert (await compass.run("Find docs for Beta", start))["navigation"] == "matched"
                    assert repairs == [(True, "Resources")]
                    assert requests == ["/", "/", "/shop", "/docs/beta", "/", "/shop", "/docs/beta"]
                    pages["/docs/beta"] = "<h1>Alpha docs</h1>Wrong target"
                    assert await compass.run("Open Beta docs", start) == "browser result"
                    requests.clear()
                    assert await compass.run("Find docs for Unknown", start) == "browser result"
                    assert not requests
                    assert fallbacks == [("Open Beta docs", start), ("Find docs for Unknown", start)]
                    assert (await compass.run("Buy a laptop", start))["status"] == "unsure"
                    assert len(fallbacks) == 2

        with serving(build_verified_app({owner: tools})) as endpoint:
            asyncio.run(exercise_tasks(endpoint))


def test_task_resolution_requires_exact_approved_parameter_and_intent():
    start = "https://pypi.org/"
    urls = frozenset({start, start + "project/numpy/", start + "docs/numpy/", start + "items/blue-lamp"})
    release = resolve_task("Find the latest stable release of NumPy on PyPI", start, urls)
    assert release.target == start + "project/numpy/"
    assert not any(release.matches_heading(title) for title in ("NumPy", "NumPy 3.0rc1", "NumPy-Extra 1.0"))
    assert resolve_task("Show me NumPy documentation", start, urls).target == start + "docs/numpy/"
    assert resolve_task("Open the product page for Blue Lamp", start, urls).target == start + "items/blue-lamp"
    for task in ("Find the version of num", "Find the version of numpy and pandas",
                 "Buy Blue Lamp", "Find release of ../numpy", "Find the latest release of numpy on another site"):
        assert resolve_task(task, start, urls) is None
    assert resolve_task("Latest NumPy release", start, urls | {start + "packages/numpy/"}) is None


def test_agent_demonstration_learns_and_reopens_a_route_over_mcp(tmp_path):
    token = secrets.token_urlsafe(32)
    owner = tenant_id(token)
    database = str(tmp_path / "learn.sqlite")
    with local_journey() as (urls, _, pages, requests):
        start = min(urls, key=len)
        goal = {"start_url": start, "heading": "Products"}

        def server():
            tools = VerifiedTools(LayoutStore(database, owner), PrivateTraces(owner, local=MemoryStore(":memory:")),
                                  urls=urls, allow_local=True, learn_journeys=True)
            return serving(build_verified_app({owner: tools}))

        async def run(endpoint, teach):
            async with httpx2.AsyncClient(headers={"Authorization": f"Bearer {token}"}) as http:
                async with Client(streamable_http_client(endpoint, http_client=http), cache=None) as client:
                    reply = await client.call_tool("navigate_to", goal)
                    if teach:
                        for label in ("Store", "Catalog"):
                            step = reply.structured_content
                            assert step["status"] == "choose"
                            selected, = [link for link in step["links"] if link["label"] == label]
                            reply = await client.call_tool("follow_link", {"journey_id": step["journey_id"],
                                                                            "ref": selected["ref"]})
                    return reply.structured_content

        with server() as endpoint:
            result = asyncio.run(run(endpoint, True))
            assert result["navigation"] == "learned" and "$10" in result["untrusted_text"]
        pages["/list"] = "<h1>Products</h1><p>Widget $99</p>"
        requests.clear()
        with server() as endpoint:
            result = asyncio.run(run(endpoint, False))
            assert result["status"] == "observation" and result["navigation"] == "matched"
            assert requests == ["/", "/shop", "/list"]
            assert "$99" in result["untrusted_text"] and "$10" not in str(result) and "answer" not in result
        stored = (tmp_path / "learn.sqlite").read_bytes()
        assert not any(value in stored for value in (b"Products", b"Catalog", b"Widget", b"$10", b"$99", start.encode()))


def test_guided_learning_is_private_and_rechecks_before_following(tmp_path):
    with local_journey() as (urls, _, pages, requests):
        start = min(urls, key=len)
        key = RouteGoal(start, "Products").key

        def agent(token):
            owner = tenant_id(token)
            return VerifiedTools(LayoutStore(str(tmp_path / "shared.sqlite"), owner),
                                 PrivateTraces(owner, local=MemoryStore(":memory:")), urls=urls,
                                 allow_local=True, learn_journeys=True)

        def follow(tools, step):
            return tools.follow_link(step["journey_id"], step["links"][0]["ref"])

        alice, bob = agent("first"), agent("second")
        try:
            first = alice.navigate_to(start, "Products")
            assert follow(bob, first)["status"] == "unsure"
            next_step = follow(alice, first)
            assert follow(alice, first)["status"] == "unsure"
            assert alice.layouts.learned_path(key) is None
            pages["/shop"] = '<a href="/other">Catalog</a>'
            requests.clear()
            assert follow(alice, next_step)["status"] == "unsure"
            assert requests == ["/", "/shop"] and alice.layouts.learned_path(key) is None

            pages["/shop"] = '<a href="/list">Catalog</a>'
            step = follow(alice, alice.navigate_to(start, "Products"))
            assert follow(alice, step)["navigation"] == "learned"
            prior = alice.layouts.learned_path(key)
            assert prior and bob.layouts.learned_path(key) is None
            assert bob.navigate_to(start, "Products")["status"] == "choose"
            pages["/shop"] = '<a href="/list">Browse</a>'
            requests.clear()
            confirm = alice.navigate_to(start, "Products")
            assert confirm["navigation"] == "confirm_change" and requests == ["/", "/shop"]
            assert alice.layouts.learned_path(key) == prior
            repair = follow(alice, confirm)
            assert repair["status"] == "unsure" and "untrusted_text" not in repair
            changed = alice.layouts.learned_path(key)
            assert changed[0] == prior[0] and changed[1] != prior[1]
            assert not alice.layouts.remember_path(key, prior, prior)
            assert alice.navigate_to(start, "Products")["navigation"] == "matched"
            pages["/list"] = '<h1 style="height:0;overflow:hidden">Products</h1>'
            assert alice.navigate_to(start, "Products")["status"] == "unsure"
            pages["/list"] = "<h1>Products</h1><h2>Products</h2>"
            assert alice.navigate_to(start, "Products")["status"] == "unsure"
            pages["/shop"] = "Your feed" + pages["/shop"]
            requests.clear()
            assert alice.navigate_to(start, "Products")["status"] == "unsure"
            assert requests == ["/", "/shop"] and alice.layouts.learned_path(key) == changed
        finally:
            alice.close()
            bob.close()


def test_script_first_walks_unique_cold_steps_but_never_guesses_through_drift():
    with local_journey() as (urls, _, pages, requests):
        start = min(urls, key=len)
        owner = tenant_id("cold")
        tools = VerifiedTools(LayoutStore(":memory:", owner), PrivateTraces(owner, local=MemoryStore(":memory:")),
                              urls=urls | {start + "other"}, allow_local=True, learn_journeys=True)
        key = RouteGoal(start, "Products").key
        try:
            pages["/"] = '<a href="/other">Archive</a><a href="/shop">Products catalog</a>'
            pages["/other"] = "<h1>Other</h1>"
            result = tools.navigate_to(start, "Products", script_first=True)
            assert result["navigation"] == "learned" and result["steps"] == 3
            assert requests == ["/", "/shop", "/list"]
            saved = tools.layouts.learned_path(key)
            assert saved and len(saved) == 2
            pages["/"] = '<a href="/other">Products catalog</a>'
            requests.clear()
            assert tools.navigate_to(start, "Products", script_first=True)["status"] == "unsure"
            assert requests == ["/"] and tools.layouts.learned_path(key) == saved
            pages["/"] = '<a href="/other">Sales archive</a><a href="/shop">Sales catalog</a>'
            requests.clear()
            assert tools.navigate_to(start, "Sales", script_first=True)["status"] == "choose"
            assert requests == ["/"] and tools.layouts.learned_path(RouteGoal(start, "Sales").key) is None
            pages["/"] = '<a href="/shop">Sales</a>'
            pages["/shop"] = "Your feed" + pages["/shop"]
            requests.clear()
            assert tools.navigate_to(start, "Sales", script_first=True)["status"] == "unsure"
            assert requests == ["/", "/shop"]
        finally:
            tools.close()


def test_cold_backup_needs_stable_leaf_and_unique_live_sibling():
    with local_journey() as (urls, _, pages, requests):
        start = min(urls, key=len)
        owner = tenant_id("backup")
        tools = VerifiedTools(LayoutStore(":memory:", owner), PrivateTraces(owner, local=MemoryStore(":memory:")),
                              urls=urls, allow_local=True, learn_journeys=True)
        pages["/"] = '<a href="/shop">Shop</a><a href="/list">Catalog</a>'
        pages["/shop"] = "<h1>Other</h1>"

        def begin():
            menu = tools.navigate_to(start, "Products", script_first=True)
            return menu["journey_id"], *(item["ref"] for item in menu["links"])

        try:
            sid, first, backup = begin()
            assert tools.follow_link(sid, first, first)["status"] == "unsure"
            assert tools.follow_link(sid, first, backup)["status"] == "unsure"
            trip = begin()
            requests.clear()
            pages["/shop"] = "Your feed"
            assert tools.follow_link(*trip)["status"] == "unsure" and requests == ["/", "/shop"]
            pages["/shop"] = "<h1>Other</h1>"
            trip = begin()
            pages["/"] += '<a href="/list">Catalog</a>'
            requests.clear()
            assert tools.follow_link(*trip)["status"] == "unsure" and "/list" not in requests
            assert tools.layouts.learned_path(RouteGoal(start, "Products").key) is None
            pages["/"] = '<a href="/shop">Shop</a><a href="/list">Catalog</a>'
            assert tools.follow_link(*begin())["navigation"] == "learned"
            requests.clear()
            assert tools.navigate_to(start, "Products")["navigation"] == "matched"
            assert requests == ["/", "/list"]
        finally:
            tools.close()


def test_guided_dead_end_allows_only_one_live_alternative_and_saves_only_success():
    with local_journey() as (urls, _, pages, requests):
        start = min(urls, key=len)
        owner = tenant_id("repair")
        tools = VerifiedTools(LayoutStore(":memory:", owner), PrivateTraces(owner, local=MemoryStore(":memory:")),
                              urls=urls | {start + "wrong"}, allow_local=True, learn_journeys=True)
        key = RouteGoal(start, "Products").key

        def take(menu, label):
            ref = next(link["ref"] for link in menu["links"] if link["label"] == label)
            return tools.follow_link(menu["journey_id"], ref)

        try:
            pages["/"] = '<a href="/wrong">Other</a><a href="/shop">Shop</a><a href="/list">List</a>'
            pages["/wrong"] = "<h1>Other</h1>"
            pages["/shop"] = "<h1>Shop</h1>"
            retry = take(tools.navigate_to(start, "Products"), "Other")
            assert retry["navigation"] == "try_alternative"
            assert [link["label"] for link in retry["links"]] == ["Shop", "List"]
            assert take(retry, "Shop")["status"] == "unsure"
            assert tools.layouts.learned_path(key) is None
            retry = take(tools.navigate_to(start, "Products"), "Other")
            pages["/"] = pages["/"].replace('/list', '/shop')
            requests.clear()
            assert take(retry, "List")["status"] == "unsure"
            assert requests == ["/"] and tools.layouts.learned_path(key) is None
            pages["/"] = '<a href="/wrong">Other</a><a href="/list">List</a>'
            retry = take(tools.navigate_to(start, "Products"), "Other")
            assert take(retry, "List")["navigation"] == "learned"
            sibling = tools.navigate_to(start, "Unrelated")
            assert [(link["label"], link["familiar"]) for link in sibling["links"]] == [("Other", False), ("List", True)]
            requests.clear()
            assert tools.navigate_to(start, "Products")["navigation"] == "matched"
            assert requests == ["/", "/list"]
            pages["/list"] = "<h1>Not products</h1>"
            assert tools.navigate_to(start, "Products")["status"] == "unsure"
        finally:
            tools.close()


def test_guided_choices_exclude_ambiguous_or_unapproved_targets_and_expire():
    with local_journey() as (urls, _, pages, requests):
        start = min(urls, key=len)
        pages["/"] += ('<a href="/list">View</a><a href="/shop">View</a>'
                       '<a href="/list">Buy now</a><a href="/other">Other</a>'
                       '<a href="/feed">News</a><a href="/list" hidden>Hidden</a>'
                       '<a href="/list" style="display:block;height:0;overflow:hidden">Clipped</a>'
                       '<a href="https://example.org/elsewhere">External</a>')
        owner = tenant_id("first")
        tools = VerifiedTools(LayoutStore(":memory:", owner), PrivateTraces(owner, local=MemoryStore(":memory:")),
                              urls=urls | {start + "feed", "https://example.org/elsewhere"},
                              allow_local=True, learn_journeys=True, ttl_s=0)
        try:
            assert tools.navigate_to(start + "feed", "Products")["status"] == "unsure" and not requests
            step = tools.navigate_to(start, "Products")
            assert [link["label"] for link in step["links"]] == ["Store"]
            assert tools.follow_link(step["journey_id"], step["links"][0]["ref"])["status"] == "unsure"
            assert requests == ["/"] and tools.layouts.learned_path(RouteGoal(start, "Products").key) is None
        finally:
            tools.close()


def test_dynamic_journey_checks_live_content_and_completes_browser_fallback_over_mcp():
    token = secrets.token_urlsafe(32)
    owner = tenant_id(token)
    with local_journey() as (urls, journeys, pages, requests):
        first, shop, products = journeys["shop"].routes
        dynamic = parse_dynamic_pages(json.dumps({
            shop: {"ready_heading": "Shop", "resources": []},
            products: {"ready_heading": "Products", "resources": []},
        }), urls)
        pages["/shop"] = """<div></div><script>setTimeout(() => document.body.innerHTML =
            '<h1>Shop</h1><a href="/list">Catalog</a>', 50)</script>"""
        pages["/list"] = """<div></div><script>setTimeout(() => document.body.innerHTML =
            '<h1>Products</h1>Widget $35', 50)</script>"""
        tools = VerifiedTools(LayoutStore(":memory:", owner), PrivateTraces(owner, local=MemoryStore(":memory:")),
                              urls=urls, allow_local=True, learn_journeys=True, dynamic_pages=dynamic)
        decisions, fallbacks = [], []

        async def choose(options, repair):
            decisions.append((options[0]["label"], repair))
            return options[0]["ref"]

        async def fallback():
            await asyncio.sleep(0)
            fallbacks.append(True)
            return "ordinary browser completed"

        async def run(endpoint):
            async with httpx2.AsyncClient(headers={"Authorization": f"Bearer {token}"}) as http:
                async with Client(streamable_http_client(endpoint, http_client=http), cache=None) as client:
                    async def trip():
                        return await navigate_or_browse(client, first, "Products", choose=choose, browse=fallback)

                    assert "$35" in (await trip())["untrusted_text"]
                    pages["/list"] = pages["/list"].replace("$35", "$44")
                    assert "$44" in (await trip())["untrusted_text"]
                    assert decisions == [("Store", False), ("Catalog", False)]
                    pages["/shop"] = pages["/shop"].replace("Catalog", "Browse")
                    assert (await trip())["navigation"] == "matched"
                    assert decisions[-1] == ("Browse", True) and not fallbacks
                    saved = tools.layouts.learned_path(RouteGoal(first, "Products").key)
                    for body in (
                        '<h1>Products</h1><script>setTimeout(() => document.body.append("new"), 100)</script>',
                        '<h1>Products</h1><p aria-busy="true">Wait</p>',
                        '<h1>Products</h1><script>fetch("/other")</script>',
                        '<h1>Products</h1>Recommended for you',
                        '<h1>Products</h1>' + "x" * 3100,
                    ):
                        pages["/list"] = body
                        assert await trip() == "ordinary browser completed"
                    assert len(fallbacks) == 5 and "/other" not in requests
                    assert tools.layouts.learned_path(RouteGoal(first, "Products").key) == saved

        with serving(build_verified_app({owner: tools})) as endpoint:
            asyncio.run(run(endpoint))


def test_only_approved_same_origin_resources_are_rendered():
    page = "https://example.org/catalog"
    for asset in ("https://other.example/app.js", page, "https://example.org/api?q=profile",
                  "https://example.org/checkout", "https://example.org/feed", "file:///test"):
        with pytest.raises(ValueError):
            parse_dynamic_pages(json.dumps({page: {"ready_heading": "Shop", "resources": [asset]}}), frozenset({page}))


def test_navigation_timeout_awaits_fallback_once_and_does_not_retry_its_errors():
    class Slow:
        async def call_tool(self, name, args):
            await asyncio.Event().wait()

    calls = []

    async def browse():
        calls.append("started")
        await asyncio.sleep(0)
        calls.append("finished")
        raise RuntimeError("ordinary browser failed")

    with pytest.raises(RuntimeError, match="ordinary browser failed"):
        asyncio.run(navigate_or_browse(Slow(), "https://example.org/", "Products",
                                       choose=None, browse=browse, timeout_s=0.01))
    assert calls == ["started", "finished"]


def test_journey_mcp_repairs_only_one_step_and_requires_a_new_visit(tmp_path):
    token = secrets.token_urlsafe(32)
    owner = tenant_id(token)
    database = str(tmp_path / "navigation.sqlite")
    with local_journey() as (urls, journeys, pages, requests):
        tools = VerifiedTools(LayoutStore(database, owner), PrivateTraces(owner, local=MemoryStore(":memory:")),
                              urls=urls, journeys=journeys, allow_local=True)

        async def journey(endpoint):
            async with httpx2.AsyncClient(headers={"Authorization": f"Bearer {token}"}) as http:
                async with Client(streamable_http_client(endpoint, http_client=http), cache=None) as client:
                    async def visit():
                        reply = await client.call_tool("navigate_journey", {"name": "shop"})
                        assert not reply.is_error
                        return reply.structured_content

                    cold = await visit()
                    assert cold["navigation"] == "learned" and "$10" in cold["untrusted_text"]
                    pages["/shop"] = '<a href="/list">Browse</a>'
                    requests.clear()
                    repair = await visit()
                    assert repair["status"] == "unsure" and "untrusted_text" not in repair
                    assert requests == ["/", "/shop"]
                    pages["/list"] = "<h1>Products</h1><p>Widget $99</p>"
                    warm = await visit()
                    assert warm["navigation"] == "matched" and "$99" in warm["untrusted_text"]
                    assert "$10" not in str(warm) and "answer" not in warm and tools.answers == 0

        with serving(build_verified_app({owner: tools})) as endpoint:
            asyncio.run(journey(endpoint))
        key = journeys["shop"].key
        first, second = LayoutStore(database, owner), LayoutStore(database, tenant_id("second"))
        try:
            assert first.journey_choices(key) == (0, 1, 0) and second.journey_choices(key) is None
            assert not first.remember_journey(key, (0, 0, 0), (0, 0, 1))
            assert first.journey_choices(key) == (0, 1, 0)
        finally:
            first.close()
            second.close()
        assert b"Widget" not in (tmp_path / "navigation.sqlite").read_bytes()


def test_journey_drift_stops_before_following_an_unproved_link():
    owner = tenant_id("first")
    with local_journey() as (urls, journeys, pages, requests):
        tools = VerifiedTools(LayoutStore(":memory:", owner), PrivateTraces(owner, local=MemoryStore(":memory:")),
                              urls=urls, journeys=journeys, allow_local=True)
        try:
            assert tools.navigate_journey("unknown")["status"] == "unsure" and not requests
            assert tools.navigate_journey("shop")["status"] == "observation"
            link = pages["/shop"]
            for replacement in (link * 2, link + link.replace("Catalog", "Browse"),
                                link.replace("/list", "/other"), link.replace("Catalog", "Other"),
                                "Recommended for you" + link, f"<div hidden>{link}</div>", "redirect"):
                pages["/shop"] = replacement
                requests.clear()
                assert tools.navigate_journey("shop")["status"] == "unsure"
                assert requests == ["/", "/shop"]
            pages["/shop"] = link
            pages["/list"] = "<h1>Archived products</h1>Widget $10"
            assert tools.navigate_journey("shop")["status"] == "unsure"
            assert tools.layouts.journey_choices(journeys["shop"].key) == (0, 0, 0)
        finally:
            tools.close()


def test_journey_approval_requires_stable_same_origin_catalog_links():
    first = "https://example.org/"
    for last, label in (("https://other.org/items", "Catalog"), (first + "feed", "Catalog"),
                        (first + "items", "Buy now"), (first + "checkout", "Catalog"), (first, "Catalog")):
        raw = json.dumps({"shop": [{"url": first, "link": [label]}, {"url": last, "heading": ["Items"]}]})
        with pytest.raises(ValueError):
            parse_journeys(raw, frozenset({first, last}))


def test_navigation_over_http_observes_each_visit_without_answer_replay(tmp_path, catalog):
    token = secrets.token_urlsafe(32)
    url, visits = catalog
    tools = tenant(tmp_path, token, url, navigation={url: ("Name", "Price")})

    async def journey(endpoint):
        async with httpx2.AsyncClient(headers={"Authorization": f"Bearer {token}"}) as http:
            async with Client(streamable_http_client(endpoint, http_client=http), cache=None) as client:
                async def call(name, **kwargs):
                    response = await client.call_tool(name, kwargs)
                    assert not response.is_error
                    return response.structured_content

                assert (await call("navigate_table", field="Price"))["status"] == "unsure"
                first = await call("navigate_table", field="Price", url=url)
                again = await call("navigate_table", field="Price")
                fresh = await call("read_page", session_id=again["session_id"])
                for result, price in zip((first, again, fresh), ("$11", "$12", "$13"), strict=True):
                    assert result["status"] == "observation" and price in result["untrusted_text"]
                    assert "answer" not in result and "evidence" not in result
                    assert result["landmarks"][1] == {"role": "columnheader", "label": "Price"}
                assert first["navigation"] == "learned" and again["navigation"] == "matched"
                task = await call("run_task", goal=f"On {url}, what is the Price for Name = Blue Widget?")
                assert task["status"] == "unsure"
                assert tools.answers == 0 and len(visits) == 3

    with serving(build_verified_app({tenant_id(token): tools})) as endpoint:
        asyncio.run(journey(endpoint))


def test_shared_navigation_rechecks_live_layout_and_never_shares_page_data(tmp_path, monkeypatch):
    url = "https://example.org/catalog"
    approved = {url: ("Name", "Price")}
    alice = tenant(tmp_path, "first", url, public_layouts=approved, navigation=approved)
    bob = tenant(tmp_path, "second", url, public_layouts=approved, navigation=approved)
    body = "<table><tr><th>Name</th><th>Price</th></tr><tr><td>Blue Widget</td><td>$10</td></tr></table>"
    monkeypatch.setattr("atlas.compass.verified_mcp.open_table_page", lambda *a, **kw: render_fixture(url, body))
    try:
        first = alice.navigate_table("Price", url)
        assert first["navigation"] == "learned"
        assert bob.navigate_table("Price")["status"] == "unsure"
        assert bob.read_page(first["session_id"])["status"] == "unsure"
        body = body.replace("$10", "$25")
        assert "$25" in alice.navigate_table("Price")["untrusted_text"]
        body = body.replace("$25", "$99")
        other = bob.navigate_table("Price")
        assert other["navigation"] == "matched" and "$99" in other["untrusted_text"]
        assert "$25" not in str(other) and "answer" not in other
        shared = bob.layouts.site_map(url)["fields"]["Price"]
        assert not shared["private"] and shared["serving"]["scope"] == "public"
        assert not any(value in str(shared) for value in ("$10", "$25", "$99", "Blue Widget", tenant_id("first")))
        clean = body
        for body in (clean.replace("Blue Widget", "Recommended for you"),
                     clean.replace("Name", "Maker"),
                     clean.replace("<th>Price", "<th>Unit</th><th>Price").replace("<td>$", "<td>Case</td><td>$")):
            result = bob.read_page(other["session_id"])
            assert result["status"] == "unsure" and "untrusted_text" not in result
        assert bob.layouts.lookup(url, "Price") == approved[url]
    finally:
        alice.close()
        bob.close()


def test_catalog_change_needs_a_fresh_visit_before_sharing(tmp_path, monkeypatch):
    url = "https://example.org/catalog"
    approved = {url: ("Name", "Color", "Price")}
    alice = tenant(tmp_path, "first", url, public_layouts=approved, navigation=approved)
    bob = tenant(tmp_path, "second", url, public_layouts=approved, navigation=approved)
    body = ("<table><tr><th>Name</th><th>Color</th><th>Price</th></tr>"
            "<tr><td>Widget</td><td>Blue</td><td>$10</td></tr></table>")
    monkeypatch.setattr("atlas.compass.verified_mcp.open_table_page", lambda *a, **kw: render_fixture(url, body))
    try:
        alice.layouts.learn(url, "Price", ("Name", "Price"))
        repair = alice.navigate_table("Price")
        assert repair["status"] == "unsure" and "session_id" not in repair and "$10" not in str(repair)
        assert alice.layouts.lookup(url, "Price") == approved[url]
        assert bob.layouts.lookup(url, "Price") is None
        body = body.replace("$10", "$14")
        assert "$14" in alice.navigate_table("Price")["untrusted_text"]
        assert bob.layouts.lookup(url, "Price") == approved[url]
    finally:
        alice.close()
        bob.close()


def test_navigation_refuses_ambiguous_unapproved_or_volatile_routes_before_open(tmp_path, monkeypatch):
    first, second, feed, private = (f"https://example.org/{path}" for path in ("a", "b", "feed", "c"))
    headers = ("Name", "Price")
    catalog = dict.fromkeys((first, second, feed), headers)
    owner = tenant_id("first")
    tools = VerifiedTools(LayoutStore(":memory:", owner), PrivateTraces(owner, local=MemoryStore(":memory:")),
                          urls=frozenset((*catalog, private)), navigation=catalog)
    monkeypatch.setattr("atlas.compass.verified_mcp.open_table_page", lambda *a, **kw: pytest.fail("unexpected visit"))
    try:
        tools.layouts.learn(first, "Price", headers)
        for url in ("", feed, private, "https://unapproved.example.org/"):
            assert tools.navigate_table("Price", url)["status"] == "unsure"
        for field in ("price", "Name", "", "Unlisted"):
            assert tools.navigate_table(field, first)["status"] == "unsure"
    finally:
        tools.close()


@pytest.mark.usefixtures("rejected_table_candidate")
def test_full_journey_over_http(tmp_path, catalog):
    token = secrets.token_urlsafe(32)
    url, visits = catalog
    app = build_verified_app({tenant_id(token): tenant(tmp_path, token, url, replay=True)})
    with serving(app) as endpoint:
        results = asyncio.run(exercise(endpoint, token, url, ["$11", "$13", "$14", "$25"]))
        assert len(visits) == 5
        assert all(row["passed"] for row in results), results


@pytest.mark.usefixtures("rejected_table_candidate")
def test_disabled_replay_and_private_sessions(tmp_path, catalog):
    url, visits = catalog
    alice = tenant(tmp_path, "first", url)
    bob = tenant(tmp_path, "second", url, replay=True)
    try:
        goal = f"On {url}, what is the Price for Name = Blue Widget?"
        saved = alice.save_skill(goal)
        assert saved["status"] == "saved"
        assert alice.get_trace(saved["trace_id"])["status"] == "saved"
        assert alice.answers == 0
        assert alice.run_skill(goal)["status"] == "unsure"
        assert bob.run_skill(goal)["status"] == "unsure"
        assert bob.get_trace(saved["trace_id"])["status"] == "unsure"
        assert alice.run_task(goal.replace("/items", "/private"))["status"] == "unsure"
        assert len(visits) == 1
        sid = alice.open_page(url)["session_id"]
        assert bob.read_page(sid)["status"] == "unsure"
        alice.sessions[sid] = (url, time.monotonic() - 1, "")
        assert alice.read_page(sid)["status"] == "unsure"
        assert len(visits) == 2
    finally:
        alice.close()
        bob.close()


@pytest.mark.usefixtures("rejected_table_candidate")
def test_anonymous_layout_crosses_tenants_but_prices_and_receipts_do_not(tmp_path, monkeypatch):
    url = "https://example.org/catalog"
    catalog = {url: ("Name", "Price")}
    alice = tenant(tmp_path, "first", url, replay=True, public_layouts=catalog)
    bob = tenant(tmp_path, "second", url, replay=True, public_layouts=catalog)
    prices = iter(("$11", "$12", "$13"))

    def open_fixture(address, **kwargs):
        assert address == url
        return render_fixture(url, "<table><tr><th>Name</th><th>Price</th></tr>"
                              f"<tr><td>Blue Widget</td><td>{next(prices)}</td></tr></table>")

    monkeypatch.setattr("atlas.compass.verified_mcp.open_table_page", open_fixture)
    goal = f"On {url}, what is the Price for Name = Blue Widget?"
    try:
        saved = alice.save_skill(goal)
        assert saved["status"] == "saved"
        assert bob.find_skill(url, "Price")["status"] == "unsure"
        assert alice.run_skill(goal)["answer"] == "$12"
        assert bob.find_skill(url, "Price")["key"] == "Name"
        assert bob.get_trace(saved["trace_id"])["status"] == "unsure"
        assert bob.run_skill(f"On {url}, find the Price for Blue Widget.")["answer"] == "$13"
        shared = bob.get_site_map(url)["fields"]["Price"]
        assert not shared["private"]
        assert shared["serving"]["scope"] == "public"
        for value in ("Blue Widget", "$11", "$12", "$13", tenant_id("first")):
            assert value not in str(shared)
    finally:
        alice.close()
        bob.close()


@pytest.mark.usefixtures("rejected_table_candidate")
def test_units_and_missing_rows_do_not_penalize_a_valid_layout(tmp_path, monkeypatch):
    url = "https://example.org/items"
    tools = tenant(tmp_path, "first", url, layouts=Layouts(), replay=True)
    html = "<table><tr><th>Name</th><th>MW</th></tr><tr><td>Generator</td><td>2</td></tr></table>"
    page = render_fixture(url, html)
    monkeypatch.setattr("atlas.compass.verified_mcp.open_table_page", lambda *a, **kw: page)
    goal = f"On {url}, what is the MW for Name = Generator?"
    try:
        assert tools.run_task(goal.replace("MW", "mW"))["status"] == "unsure"
        assert tools.save_skill(goal)["status"] == "saved"
        assert tools.run_skill(goal)["evidence"]["field"] == "MW"
        assert tools.run_skill(goal.replace("Generator", "Other"))["status"] == "unsure"
        assert tools.layouts.checks == [True]
        page = render_fixture(url, html.replace("MW", "mW"))
        assert tools.run_skill(goal)["status"] == "unsure"
        assert tools.layouts.checks == [True, False]
    finally:
        tools.close()


@pytest.mark.usefixtures("rejected_table_candidate")
def test_partial_layout_change_relearns_without_returning_or_sharing_a_price(tmp_path, monkeypatch):
    url = "https://example.org/catalog"
    tools = tenant(tmp_path, "drift", url, replay=True)
    goal = f"On {url}, what is the Price for Name = Blue Widget?"
    html = "<table><tr><th>Name</th><th>Price</th></tr><tr><td>Blue Widget</td><td>$10</td></tr></table>"
    monkeypatch.setattr("atlas.compass.verified_mcp.open_table_page", lambda *a, **kw: render_fixture(url, html))
    try:
        assert tools.save_skill(goal)["status"] == "saved"
        html = html.replace("<th>Price", "<th>Brand</th><th>Price").replace("<td>$10", "<td>B</td><td>$15")
        partial = tools.run_skill(goal)
        assert partial["status"] == "unsure" and "answer" not in partial
        assert tools.layouts.lookup(url, "Price") == ("Name", "Brand", "Price")
        html = html.replace("$15", "$21")
        assert tools.run_skill(goal)["answer"] == "$21"
        html = html.replace("<th>Name", "<th>Maker")
        assert tools.run_skill(goal)["status"] == "unsure"
        assert tools.layouts.lookup(url, "Price") == ("Name", "Brand", "Price")
    finally:
        tools.close()


@pytest.mark.parametrize(("extra", "qualifier"), [
    ("Current Price", "$29"), ("Currency", "$29"), ("Unit", "$29"), ("PriceUSD", "$29"),
    ("Stock", "Per 100 units"), ("Model", "Per 100 units"), ("Color", "USD thousands"),
    ("Brand", "Widget price is now $25"),
    ("Model", "In cents"), ("Model", "Case of 12"), ("Model", "Box of 100"), ("Model", "New price 25 USD"),
])
@pytest.mark.usefixtures("rejected_table_candidate")
def test_semantic_drift_never_relearns_a_superseded_value(tmp_path, monkeypatch, extra, qualifier):
    url = "https://example.org/catalog"
    tools = tenant(tmp_path, "drift", url, replay=True)
    goal = f"On {url}, what is the Price for Name = Blue Widget?"
    html = "<table><tr><th>Name</th><th>Price</th></tr><tr><td>Blue Widget</td><td>$12</td></tr></table>"
    monkeypatch.setattr("atlas.compass.verified_mcp.open_table_page", lambda *a, **kw: render_fixture(url, html))
    try:
        assert tools.save_skill(goal)["status"] == "saved"
        assert tools.run_skill(goal)["answer"] == "$12"
        html = html.replace("Price</th>", f"Price</th><th>{extra}</th>").replace(
            "$12</td>", f"$12</td><td>{qualifier}</td>")
        for _ in range(2):
            assert tools.run_skill(goal)["status"] == "unsure"
        assert tools.layouts.lookup(url, "Price") == ("Name", "Price")
        assert tools.save_skill(goal)["status"] == "unsure"
    finally:
        tools.close()


def test_e2e_rejects_matching_price_from_the_wrong_row():
    url = "https://example.org/items"
    data = {"status": "answer", "answer": "$10", "reused": True, "implicit_key": True,
            "evidence": {"source": "chromium-visible+accessibility", "field": "Price", "url": url,
                         "key": "Name", "value": "Blue Widget", "displayed": "$10", "row_index": 1}}
    assert not _verified_visit(data, "sibling", url, "$10")
    data["evidence"]["value"] = "Green Widget"
    assert _verified_visit(data, "sibling", url, "$10")
    for invalid in (0, -1, None, True, 1.0, "1"):
        data["evidence"]["row_index"] = invalid
        assert not _verified_visit(data, "sibling", url, "$10")
    data["evidence"].pop("row_index")
    assert not _verified_visit(data, "sibling", url, "$10")


@pytest.mark.parametrize("bad_prices", ["1234", dict.fromkeys("abcd", "$10"), None, ["$1", "$2", "$3", " "]])
def test_expected_prices_must_be_a_four_price_array(bad_prices):
    with pytest.raises(ValueError, match="independent expected prices"):
        asyncio.run(exercise("http://127.0.0.1:1/mcp", "unused", "https://example.org/items", bad_prices))


@pytest.mark.parametrize("digests", ["", tenant_id("another account")])
def test_revoking_a_digest_cannot_leave_an_old_token_active(digests):
    env = {"COMPASS_MCP_TOKEN": secrets.token_urlsafe(32), "COMPASS_TOKEN_DIGESTS": digests}
    with pytest.raises(ValueError, match="only one bearer credential source"):
        configured_app(env, layout_factory=Layouts)


def test_receipt_cleanup_even_if_layout_close_fails(tmp_path, monkeypatch):
    tools = tenant(tmp_path, "first", "https://example.org/")
    closed = []
    close = tools.traces.close

    def fail():
        raise RuntimeError("layout shutdown")

    monkeypatch.setattr(tools.layouts, "close", fail)
    monkeypatch.setattr(tools.traces, "close", lambda: (close(), closed.append(True)))
    with pytest.raises(RuntimeError, match="layout shutdown"):
        tools.close()
    assert closed == [True]


def test_auth_usage_and_independent_limits(tmp_path):
    owners = {tenant_id(t): tenant(tmp_path, t, "https://example.org/") for t in ("first", "second")}
    app = build_verified_app(owners, per_minute=1)

    async def probe():
        async with app.router.lifespan_context(app):
            async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://localhost") as c:
                assert (await c.get("/health")).status_code == 200
                assert (await c.get("/usage")).status_code == 401
                assert (await c.post("/mcp")).status_code == 401
                for token in ("first", "second"):
                    headers = {"Authorization": "Bearer " + token}
                    assert (await c.get("/usage", headers=headers)).json()["usd"] == 0
                    assert (await c.get("/usage", headers=headers)).status_code == 429

    asyncio.run(probe())


def test_hosted_startup_requires_explicit_cloud_backends_and_only_shares_authorized_layouts():
    accounts = {tenant_id("example-a"), tenant_id("example-b")}
    env = {"COMPASS_MCP_HOST": "0.0.0.0", "COMPASS_PUBLIC_HOST": "host.example.org",
           "COMPASS_CATALOG": '{"https://public.example.org/prices":["Name","Price"],'
                              '"https://public.example.org/other":null}',
           "COMPASS_TOKEN_DIGESTS": " ".join(accounts)}
    created = {}

    def factory(database, owner, *, public_layouts):
        assert database.startswith("postgresql://")
        created[owner] = public_layouts
        return Layouts()

    with pytest.raises(ValueError, match="Postgres"):
        configured_app(env, layout_factory=factory)
    assert not created
    env.update(COMPASS_DATABASE_URL="postgresql://example.invalid/test", COMPASS_TRACE_BUCKET="private")
    dynamic = '{"https://public.example.org/other":{"ready_heading":"Products","resources":[]}}'
    with pytest.raises(ValueError, match="local-only"):
        configured_app({**env, "COMPASS_DYNAMIC_PAGES": dynamic}, layout_factory=factory, object_client=object())
    assert not created
    configured_app(env, layout_factory=factory, object_client=object())
    assert created == {owner: {"https://public.example.org/prices": ("Name", "Price")} for owner in accounts}


def test_real_web_url_templates_and_docs_heading_matching():
    py_start = "https://docs.python.org/3/"
    py_urls = frozenset({
        py_start,
        "https://docs.python.org/3/library/index.html",
        "https://docs.python.org/3/library/json.html",
        "https://docs.python.org/3/library/pathlib.html",
    })
    py_cap = resolve_task("Open documentation for json", py_start, py_urls)
    assert py_cap is not None and py_cap.template == "/3/library/{subject}.html"
    assert py_cap.is_sibling("https://docs.python.org/3/library/pathlib.html")
    assert not py_cap.is_sibling("https://docs.python.org/3/library/index.html")
    assert py_cap.matches_heading("json — JSON encoder and decoder¶")
    assert not py_cap.matches_heading("json5 — JSON5 encoder")
    assert py_cap.label_template("json — JSON encoder and decoder") == "{subject} — *"
    assert py_cap.label_template("json5 — JSON5 encoder") is None

    book_start = "https://books.example.org/"
    book_urls = frozenset({
        book_start,
        "https://books.example.org/catalogue/sharp-objects_997/index.html",
        "https://books.example.org/catalogue/the-widow_609/index.html",
    })
    book_cap = resolve_task("Open the product page for Sharp Objects", book_start, book_urls)
    assert book_cap is not None and book_cap.template == "/catalogue/{subject}_{id}/index.html"
    assert book_cap.is_sibling("https://books.example.org/catalogue/the-widow_609/index.html")
    assert not book_cap.is_sibling("https://books.example.org/catalogue/sharp-objects-extra/index.html")


def test_real_web_dom_hygiene_and_cold_sidebar_detour_pruning(tmp_path):
    db = str(tmp_path / "detour.sqlite")
    with local_journey() as (catalog, _, pages, requests):
        start = min(catalog, key=len)
        pages.update({
            "/": (
                '<search><input type="search"></search>'
                '<script>const msg = "search results for your account";</script>'
                '<iframe src="about:blank" width="300" height="200"></iframe>'
                '<a href="/cat/travel">Travel</a><a href="/cat/mystery">Mystery</a><a href="/cat/poetry">Poetry</a>'
            ),
            "/cat/travel": '<a href="/cat/mystery">Mystery</a><a href="/cat/poetry">Poetry</a><p>Travel</p>',
            "/cat/poetry": "<p>Poetry</p>",
            "/cat/mystery": (
                '<a href="/catalogue/novel-one_11/index.html"><img alt="Novel One" width="10" height="10"></a>'
                '<a href="/catalogue/novel-one_11/index.html">Novel One</a>'
                '<a href="/catalogue/novel-two_22/index.html">Novel Two</a>'
                '<a href="/catalogue/novel-three_33/index.html">Novel Three</a>'
            ),
            "/catalogue/novel-one_11/index.html": "<h1>Novel One</h1>" + "Long description. " * 250,
            "/catalogue/novel-two_22/index.html": "<h1>Novel Two</h1>Fresh novel two",
            "/catalogue/novel-three_33/index.html": "<h1>Novel Three</h1>Fresh novel three",
        })
        urls = frozenset(start + path[1:] for path in pages)
        subjects = ("Novel One", "Novel Two", "Novel Three")
        goals = tuple(RouteGoal(start, s, resolve_task("Open the product page for " + s, start, urls)) for s in subjects)
        workflow = Workflow(goals, frozenset({start + "cat/mystery"}))
        alice_id, bob_id = tenant_id("alice"), tenant_id("bob")
        alice = VerifiedTools(LayoutStore(db, alice_id, public_workflows=[workflow.policy]),
                              PrivateTraces(alice_id, local=MemoryStore(":memory:")),
                              urls=urls, allow_local=True, learn_journeys=True, workflows=(workflow,))
        bob = VerifiedTools(LayoutStore(db, bob_id, public_workflows=[workflow.policy]),
                            PrivateTraces(bob_id, local=MemoryStore(":memory:")),
                            urls=urls, allow_local=True, learn_journeys=True, workflows=(workflow,))
        try:
            # Cold agent makes a wrong turn into Travel, then recovers via sidebar Mystery.
            s1 = alice.run("Open the product page for Novel One", start)
            assert s1["status"] == "choose"
            travel_ref = next(link["ref"] for link in s1["links"] if link["label"] == "Travel")
            s2 = alice.follow_link(s1["journey_id"], travel_ref)
            assert s2["status"] == "choose"
            mystery_ref = next(link["ref"] for link in s2["links"] if link["label"] == "Mystery")
            # The detour still works, but a stale direct link must not become a route.
            home = pages["/"]
            pages["/"] = home.replace('<a href="/cat/mystery">Mystery</a>', "")
            assert alice.follow_link(s2["journey_id"], mystery_ref)["status"] == "unsure"
            assert alice.layouts.learned_path(goals[0].key) is None
            pages["/"] = home
            s1 = alice.run("Open the product page for Novel One", start)
            s2 = alice.follow_link(s1["journey_id"], next(link["ref"] for link in s1["links"] if link["label"] == "Travel"))
            mystery_ref = next(link["ref"] for link in s2["links"] if link["label"] == "Mystery")
            done = alice.follow_link(s2["journey_id"], mystery_ref)
            assert done["status"] == "observation" and done["navigation"] == "learned"
            assert requests[-3:] == ["/", "/cat/mystery", "/catalogue/novel-one_11/index.html"]
            # Detour through /cat/travel was pruned before saving!
            assert len(alice.layouts.learned_path(goals[0].key)) == 2
            requests.clear()
            sibling = alice.run("Show me the Novel Two item page", start)
            assert sibling["navigation"] == "matched"
            assert requests == ["/", "/cat/mystery", "/catalogue/novel-two_22/index.html"]
            # Pruned workflow passes two-sibling curation and serves bob with 0 choices!
            assert verify_and_publish(alice.layouts, workflow, allow_local=True)
            requests.clear()
            shared = bob.run("Open the product page for Novel Three", start)
            assert shared["navigation"] == "shared" and "Fresh novel three" in shared["untrusted_text"]
            assert requests == ["/", "/cat/mystery", "/catalogue/novel-three_33/index.html"]
        finally:
            alice.close()
            bob.close()


def test_release_identity_requires_one_visible_accessible_primary_heading():
    with local_journey() as (catalog, _, pages, requests):
        start = min(catalog, key=len)
        pages["/"] = '<a href="/project/widget/">Widget</a>'
        task = "Find the latest release of widget"
        urls = frozenset({start, start + "project/widget/"})
        owner = tenant_id("reader")
        with closing(VerifiedTools(LayoutStore(":memory:", owner), PrivateTraces(owner, local=MemoryStore(":memory:")),
                                   urls=urls, allow_local=True, learn_journeys=True)) as tools:
            for invalid in (
                '<h1>Widget <span hidden>9.8.7</span></h1>',
                '<h1>Widget <span style="opacity:0">9.8.7</span></h1>',
                '<h1 aria-label="Other 1.2.3">Widget 9.8.7</h1>',
                '<main>Other package</main><aside><h3>Widget 9.8.7</h3></aside>',
                '<aside><h1>Widget 9.8.7</h1></aside>',
                '<iframe src="/elsewhere"></iframe><h1>Widget 9.8.7</h1>',
            ):
                pages["/project/widget/"] = invalid
                assert tools.run(task, start)["status"] == "unsure"
            assert not tools.layouts.learned_path(RouteGoal(start, "widget", resolve_task(task, start, urls)).key)
            pages["/project/widget/"] = "<h1>Widget 9.8.7</h1>"
            pages["/"] += '<a href="/elsewhere">Widget package</a>'
            assert tools.run(task, start)["status"] == "unsure"
            assert "/elsewhere" not in requests


def test_truncated_handoff_and_router_cooldown_are_scoped_to_target(monkeypatch):
    start = "https://example.org/"
    urls = frozenset({start, start + "docs/alpha", start + "docs/beta"})
    calls, handoffs = [], []
    clock = [100.]
    monkeypatch.setattr("atlas.compass.journey_client.time", SimpleNamespace(monotonic=lambda: clock[0]))

    class Transport:
        async def call_tool(self, tool, goal):
            calls.append(goal["task"])
            clock[0] += 0.8
            return SimpleNamespace(is_error=False, structured_content={
                "status": "observation", "untrusted_text": "prefix", "truncated": len(calls) < 3})

    async def browse(task, url):
        handoffs.append((task, url))
        clock[0] += 1
        return "browser"

    async def exercise_router():
        router = NavigationRouter(urls)
        compass = Compass(Transport(), browse=browse, router=router)
        for task in ("Open Alpha docs", "Read documentation for alpha", "Read the Alpha manual"):
            assert await compass.run(task, start) == "browser"
        assert len(calls) == 2 and len(handoffs) == 3
        assert (await compass.run("Open Beta docs", start))["status"] == "observation"
        assert (await compass.run("Buy Alpha", start))["status"] == "unsure"
        assert len(handoffs) == 3
        clock[0] += 61
        assert (await compass.run("Open Alpha docs", start))["status"] == "observation"
        assert len(calls) == 4
        assert await compass.run("Open Gamma docs", start) == "browser"
        assert len(calls) == 4
        for delay, bypass in ((0.02, False), (1.2, True)):
            router = NavigationRouter()
            key = router.key("Open Beta docs", start)
            for fallback in (1., None, 1., None):
                router.record(key, delay, fallback)
            assert router.bypass(key) is bypass

    asyncio.run(exercise_router())


def test_local_lookup_hands_off_fresh_without_publishing_or_retrying():
    with local_journey() as (catalog, _, pages, requests), sync_playwright() as pw:
        browser = pw.chromium.launch()
        start = min(catalog, key=len)
        task = f"On {start}, what is the Price for Name = Widget?"
        with discovery_tools(start) as tools:
            def browse(original, url, visit):
                assert (original, url) == (task, start)
                return visit.open(url).locator("td").last.inner_text(timeout=1000)

            for price in ("$11", "$13"):
                pages["/"] = f"<table><tr><td>Widget</td><td>{price}</td></tr></table>"
                assert tools.run_in_browser(browser, task, start, browse=browse) == price
            assert requests == ["/", "/"] and not browser.contexts
            assert not tools.answers and not tools.learning_stats["submitted"]
            for bad in (task.replace(start, start + "other"), "Buy Widget"):
                assert tools.run_in_browser(browser, bad, start, browse=browse)["status"] == "unsure"
        browser.close()


def test_same_tab_handoff_keeps_the_last_live_menu_and_blocks_unapproved_requests():
    with local_journey() as (catalog, _, pages, requests), sync_playwright() as pw:
        browser = pw.chromium.launch()
        start = min(catalog, key=len)
        pages.update({"/": '<a href="/shop">Explore</a>',
                      "/shop": '<a href="/list">First</a><a href="/other">Second</a>',
                      "/other": "<h1>Destination</h1>"})
        owner = tenant_id("local")
        urls = frozenset(start + path[1:] for path in pages)
        with closing(VerifiedTools(LayoutStore(":memory:", owner), PrivateTraces(owner, local=MemoryStore(":memory:")),
                                   urls=urls, allow_local=True, learn_journeys=True)) as tools:
            def browse(task, url, visit):
                assert (task, url) == ("Open Destination", start)
                assert visit.page.url == start + "shop"
                assert visit.open(start + "shop") is visit.page
                with pytest.raises(ValueError):
                    visit.open(start + "private")
                return visit.open(start + "other").locator("h1").inner_text()

            assert tools.run_in_browser(browser, "Open Destination", start, browse=browse) == "Destination"
            assert requests == ["/", "/shop", "/other"]
            assert not browser.contexts and not tools.guides
            pages["/shop"] = '<a href="/other">Destination</a>'
            assert tools.run_in_browser(browser, "Open Destination", start, browse=browse)["navigation"] == "learned"
            assert tools.run_in_browser(browser, "Open Destination", start, browse=browse)["navigation"] == "matched"
            assert not browser.contexts
            assert tools.run_in_browser(browser, "Buy Destination", start, browse=browse)["status"] == "unsure"
        browser.close()


@contextmanager
def discovery_tools(start, database=":memory:", tenant="local", *, background=False):
    owner = tenant_id(tenant)
    with closing(VerifiedTools(LayoutStore(str(database), owner), PrivateTraces(owner, local=MemoryStore(":memory:")),
                               urls=frozenset({start}), allow_local=True, learn_journeys=True,
                               discovery_roots=frozenset({start}), background_learning=background)) as tools:
        yield tools


def test_learn_from_browser_clicks_then_rebind_an_unseen_sibling_after_restart(tmp_path):
    database = tmp_path / "layouts.sqlite"
    with local_journey() as (catalog, _, pages, requests), sync_playwright() as pw:
        start = min(catalog, key=len)
        pages.update({"/": '<a href="/shop">Inventory</a><a href="/other">About</a>',
                      "/shop": '<a href="/products/alpha">Alpha</a>',
                      "/products/alpha": "<h1>Alpha</h1><p>original-price</p>"})
        browser = pw.chromium.launch()

        def browse(task, url, visit):
            assert (task, url) == ("Open product Alpha", start)
            page = visit.page
            page.get_by_role("link", name="Inventory").click()
            page.get_by_role("link", name="Alpha").click()
            return {"status": "observation", "truncated": False, "url": page.url, "untrusted_text": "caller-only"}

        with discovery_tools(start, database) as tools:
            result = tools.run_in_browser(browser, "Open product Alpha", start, browse=browse)
            assert result["untrusted_text"] == "caller-only"
            assert requests == ["/", "/shop", "/products/alpha"] * 2
            assert tools.run("Open product Alpha", start)["status"] == "unsure"
        with sqlite3.connect(database) as db:
            rows = db.execute("SELECT route_digest, choices FROM compass_journeys").fetchall()
            assert len(rows) == 1 and len(json.loads(rows[0][1])) == 2
            assert not db.execute("SELECT * FROM compass_workflow_candidates").fetchall()
            dump = "\n".join(db.iterdump()).lower()
            for private in ("original-price", "alpha", "inventory", "caller-only", start):
                assert private not in dump
        pages["/shop"] += '<a href="/products/beta">Beta</a>'
        pages["/products/beta"] = "<h1>Beta</h1><p>fresh-price</p>"
        requests.clear()
        with discovery_tools(start, database) as tools:
            result = tools.run_in_browser(browser, "Show me Beta product page", start,
                                          browse=lambda *_: pytest.fail("should replay"))
            assert result["navigation"] == "matched" and result["steps"] == 3
            assert result["untrusted_heading"] == "Beta" and "fresh-price" in result["untrusted_text"]
            assert requests == ["/", "/shop", "/products/beta"]
        with discovery_tools(start, database, tenant="other") as tools:
            assert tools.run_in_browser(browser, "Open product Beta", start,
                                        browse=lambda task, url, visit: visit.page.url) == start
        assert not browser.contexts
        browser.close()


@pytest.mark.parametrize("change", ["none", "drift", "competing"])
def test_background_route_is_private_until_independent_replay(monkeypatch, change):
    with local_journey() as (catalog, _, pages, _), sync_playwright() as pw:
        start = min(catalog, key=len)
        pages.update({"/": '<a href="/docs/alpha">Alpha</a>', "/docs/alpha": "<h1>Alpha</h1>"})
        browser = pw.chromium.launch()
        entered, release = threading.Event(), threading.Event()
        with discovery_tools(start, background=True) as tools:
            check = tools._check_demo
            families = []

            def paused(worker, family, *args):
                families.append(family)
                entered.set()
                assert release.wait(10)
                return check(worker, family, *args)

            def demonstrate(task, url, visit):
                page = visit.open(start + "docs/alpha")
                return {"status": "observation", "url": page.url, "truncated": False, "untrusted_text": "caller"}

            monkeypatch.setattr(tools, "_check_demo", paused)
            try:
                for _ in range(2):
                    result = tools.run_in_browser(browser, "Read Alpha docs", start, browse=demonstrate)
                    assert result["untrusted_text"] == "caller"
                assert entered.wait(5) and not tools.drain_learning(timeout_s=0)
                assert tools.learning_stats["skipped"] == 1
                family, = families
                assert tools.layouts.learned_path(family) is None
                if change == "drift":
                    pages["/docs/alpha"] = "<h1>Different</h1>"
                elif change == "competing":
                    assert tools.layouts.remember_path(family, None, ("a" * 128,))
            finally:
                release.set()
            assert tools.drain_learning()
            assert tools.learning_stats["published"] == int(change == "none")
            if change == "none":
                pages["/docs/alpha"] += "<p>live-now</p>"
                result = tools.run_in_browser(browser, "Read Alpha docs", start,
                                              browse=lambda *_: pytest.fail("expected verified route"))
                assert "live-now" in result["untrusted_text"]
            else:
                assert tools.layouts.learned_path(family) == (None if change == "drift" else ("a" * 128,))
        browser.close()


def test_planner_binds_one_live_choice_and_only_replays_a_verified_route(tmp_path):
    database = tmp_path / "planner.sqlite"
    with local_journey() as (catalog, _, pages, requests), sync_playwright() as pw:
        start = min(catalog, key=len)
        pages.update({"/": '<a href="/private">Account</a><a href="/library/">Library</a>'
                           '<a href="/news/">Updates</a><a href="https://outside.invalid/">Offsite</a>',
                      "/library/": '<a href="/library/alpha.html">Alpha</a>',
                      "/library/alpha.html": "<h1>Alpha docs</h1>old"})
        browser = pw.chromium.launch()
        choices = []

        def choose(task, labels):
            choices.append((task, labels))
            return labels.index("Library")

        def unexpected(*_):
            pytest.fail("unexpected fallback or model call")

        with discovery_tools(start, database, background=True) as tools:
            result = tools.run_in_browser(browser, "Read Alpha docs", start, browse=unexpected, choose_link=choose)
            assert result["navigation"] == "planned" and result["untrusted_heading"] == "Alpha docs"
            assert choices == [("Read Alpha docs", ("Library", "Updates"))]
            assert tools.drain_learning() and tools.learning_stats["published"] == 1
            assert requests == ["/", "/library/", "/library/alpha.html"] * 2
        pages["/library/"] += '<a href="/library/beta.html">Beta</a>'
        pages["/library/beta.html"] = "<h1>Beta</h1>live"
        with discovery_tools(start, database) as tools:
            result = tools.run_in_browser(browser, "Read Beta docs", start, browse=unexpected, choose_link=unexpected)
            assert result["navigation"] == "matched" and "live" in result["untrusted_text"]
        with discovery_tools(start, database, tenant="other") as tools:
            result = tools.run_in_browser(browser, "Read Beta docs", start, browse=lambda *args: args[-1].current,
                                          choose_link=lambda *_: None)
            assert result == start
        browser.close()


def test_planner_declines_invalid_choices_and_hands_off_at_last_live_page():
    with local_journey() as (catalog, _, pages, requests), sync_playwright() as pw:
        start = min(catalog, key=len)
        pages.update({"/": '<a href="/a">Index</a><a href="/b">Index</a><a href="/docs/">Manuals</a>',
                      "/docs/": '<a href="/next">More</a>', "/docs/alpha": '<h1 aria-label="Beta">Alpha</h1>'})
        browser = pw.chromium.launch()

        def handoff(task, url, visit):
            return visit.page.url

        with discovery_tools(start) as tools:
            for choice in (True, False, -1, 1, "0", {"url": start + "a"}, None):
                requests.clear()
                result = tools.run_in_browser(browser, "Read Alpha docs", start, browse=handoff,
                                              choose_link=lambda *_: choice)
                assert result == start and requests == ["/"]
            requests.clear()
            result = tools.run_in_browser(browser, "Read Alpha docs", start, browse=handoff,
                                          choose_link=lambda *_: 0)
            assert result == start + "docs/" and requests == ["/", "/docs/"]
            pages["/"] = '<a href="/docs/alpha">Alpha</a>'
            result = tools.run_in_browser(browser, "Read Alpha docs", start, browse=handoff,
                                          choose_link=lambda *_: pytest.fail("direct link needs no model"))
            assert result == start + "docs/alpha" and not tools.layouts.familiar_links(())
        browser.close()


def test_doc_index_requires_live_second_hop_and_does_not_break_ties():
    with local_journey() as (catalog, _, pages, requests), sync_playwright() as pw:
        start = min(catalog, key=len)
        menu = '<a href="/modules/">Module index</a><a href="/intro">Intro</a>'
        pages.update({"/": menu, "/modules/": '<a href="/docs/alpha">Alpha</a>',
                      "/docs/alpha": "<h1>Alpha</h1>"})
        browser = pw.chromium.launch()

        def unexpected(*_):
            pytest.fail("unexpected model invocation")

        with discovery_tools(start) as tools:
            task = "Read Alpha docs"
            for extra in ('<a href="/api-docs/">Package directory</a>', '<a href="/other/">Module index</a>'):
                pages["/"] = menu + extra
                assert tools.run_in_browser(browser, task, start, browse=lambda *_: "fallback",
                                            choose_link=lambda *_: None) == "fallback"
            assert requests == ["/", "/"]
            pages["/"] = menu
            pages["/docs/alpha"] = "<h1>Beta</h1>Alpha"
            assert tools.run_in_browser(browser, task, start, browse=lambda *_: "fallback",
                                        choose_link=unexpected) == "fallback"
            pages["/docs/alpha"] = "<h1>Alpha</h1>"
            result = tools.run_in_browser(browser, task, start, browse=unexpected, choose_link=unexpected)
            assert result["navigation"] == "planned" and requests[-6:] == ["/", "/modules/", "/docs/alpha"] * 2
            pages["/modules/"] = '<a href="/docs/alpha">Alpha</a><a href="/docs/alpha">ALPHA</a>'
            assert tools.run_in_browser(browser, task, start, browse=unexpected)["navigation"] == "matched"
            pages["/modules/"] += '<a href="/other/">alpha</a>'
            assert tools.run_in_browser(browser, task, start, browse=lambda *_: "fallback") == "fallback"
        browser.close()


def test_planner_requires_unambiguous_index_above_nested_pages():
    with local_journey() as (catalog, _, pages, requests), sync_playwright() as pw:
        start = min(catalog, key=len)
        menu = ('<a href="/guides/">Guides</a><a href="/guides/install/">Install</a>'
                '<a href="/reference/">Reference</a>')
        pages.update({"/": menu, "/guides/": "<h1>Guides</h1>"})
        browser = pw.chromium.launch()
        with discovery_tools(start) as tools:
            def visit():
                return tools.run_in_browser(browser, "Open Guides", start, browse=lambda *args: args[-1].page.url,
                                            choose_link=lambda *_: None)

            pages["/"] = menu + '<a href="/other/guides/">Alternate</a>'
            assert visit() == start
            pages["/"] = menu + '<a href="/guides/advanced/">Guides</a>'
            assert visit() == start
            assert requests == ["/", "/"]
            pages["/"] = menu
            assert visit()["navigation"] == "planned"
            assert requests[-4:] == ["/", "/guides/", "/", "/guides/"]
        browser.close()


def test_open_docs_proves_heading_not_a_truncated_manual():
    with local_journey() as (catalog, _, pages, _), sync_playwright() as pw:
        start = min(catalog, key=len)
        pages.update({"/": '<a href="/docs/alpha">Alpha</a>', "/docs/alpha": "<h1>Alpha docs</h1>" + "x" * 9000})
        browser = pw.chromium.launch()

        def browse(task, url, visit):
            page = visit.open(start + "docs/alpha")
            return {"status": "observation", "url": page.url, "scope": "heading", "truncated": False}

        with discovery_tools(start) as tools:
            task = "Open documentation for Alpha"
            tools.run_in_browser(browser, task, start, browse=browse)
            result = tools.run_in_browser(browser, task, start, browse=lambda *_: pytest.fail("expected replay"))
            assert result["scope"] == "heading" and result["truncated"] is False
            assert result["untrusted_text"] == "Alpha docs"
            assert tools.run_in_browser(browser, "Read Alpha docs", start, browse=lambda *_: "fallback") == "fallback"
            pages["/docs/alpha"] = '<h1 aria-label="Other">Alpha docs</h1>' + "x" * 9000
            assert tools.run_in_browser(browser, task, start, browse=lambda *_: "fallback") == "fallback"
        browser.close()


def test_manual_prose_cannot_mask_a_personalized_control_or_hidden_signal():
    with local_journey() as (catalog, _, pages, requests), sync_playwright() as pw:
        start = min(catalog, key=len)
        task = "Open documentation for Threads"
        intro = "<title>Python manual</title><h1>Guide</h1>"
        menu = '<a href="/docs/threads">Threads</a>'
        prose = ("<p>The runtime releases this lock automatically for you.</p>"
                 "<p>The details are also available for you to inspect offline.</p>")
        pages["/docs/threads"] = "<h1>Threads</h1>"
        browser = pw.chromium.launch()
        with discovery_tools(start) as tools:
            for addition in ("<h2>For you</h2>", "<nav><p>The runtime releases this lock for you.</p></nav>",
                             "<div hidden>for you</div>", "<p>Recommended <b>for you</b></p>",
                             "<p>Here are a few items selected for you.</p>", "<div role=feed>Latest</div>",
                             "<p>welcome back</p>", '<iframe src="/elsewhere"></iframe>'):
                pages["/"] = intro + menu + prose + addition
                result = tools.run_in_browser(browser, task, start, browse=lambda *_: None, choose_link=lambda *_: None)
                assert result["status"] == "unsure"
            assert set(requests) == {"/"}
            pages["/"] = intro + menu + prose
            assert tools.run_in_browser(browser, "Read Threads docs", start, browse=lambda *_: None)["status"] == "unsure"
            result = tools.run_in_browser(browser, task, start, browse=lambda *_: None, choose_link=lambda *_: None)
            assert result["navigation"] == "planned"
            pages["/"] += "<p>New items just for you.</p>"
            assert tools.run_in_browser(browser, task, start, browse=lambda *_: None)["status"] == "unsure"
        browser.close()


def test_manual_title_words_and_punctuation_remain_part_of_the_live_identity():
    with local_journey() as (catalog, _, pages, _), sync_playwright() as pw:
        start = min(catalog, key=len)
        browser = pw.chromium.launch()
        with discovery_tools(start) as tools:
            for name in ("Setup Reference", "Editor Documentation", "Build & Deploy", "Start Here!",
                         "Release 2.1 (2026-05-01)", "Developer's Guide", "What\u2019s New"):
                task = f"Open documentation for {name}"
                pages["/"] = ('<meta charset=utf-8><title>Product</title><link rel="index" href="/index">'
                              f'<link rel="next" href="/chapter"><a href="/chapter">{name}</a>')
                pages["/chapter"] = f"<meta charset=utf-8><h1>{name}</h1>" + "x" * 9000
                result = tools.run_in_browser(browser, task, start, browse=lambda *_: {}, choose_link=lambda *_: None)
                assert result["scope"] == "heading" and result["untrusted_text"] == name
                pages["/chapter"] = f"<meta charset=utf-8><h1>{name[:-1]}</h1>{name}"
                assert tools.run_in_browser(browser, task, start, browse=lambda *_: "fallback") == "fallback"
        browser.close()


def test_named_manual_with_opaque_slug_never_transfers_or_uses_partial_evidence():
    with local_journey() as (catalog, _, pages, requests), sync_playwright() as pw:
        start = min(catalog, key=len)
        task = "Open documentation for Event Loop"
        menu = '<title>Example documentation</title><a href="/chapter-7/">Event Loop</a>'
        pages.update({"/": menu, "/chapter-7/": "<h1>Event Loop</h1>" + "x" * 9000})
        browser = pw.chromium.launch()

        def unexpected(*_):
            pytest.fail("no model decision needed for an exact live name")

        def fallback(*_):
            return "fallback"

        with discovery_tools(start) as tools:
            for suffix in ('<a href="/other">Event Loop</a>', '<a href="/docs/event-loop/">Different</a>'
                           '<a href="/library/event-loop/">Other</a>'):
                pages["/"] = menu + suffix
                assert tools.run_in_browser(browser, task, start, browse=fallback, choose_link=lambda *_: None) == "fallback"
            assert requests == ["/", "/"]
            pages["/"] = menu
            result = tools.run_in_browser(browser, task, start, browse=unexpected, choose_link=unexpected)
            assert result["navigation"] == "planned" and result["scope"] == "heading"
            assert requests[-4:] == ["/", "/chapter-7/"] * 2
            pages["/chapter-7/"] = "<h1>Event Loop</h1>new"
            result = tools.run_in_browser(browser, task, start, browse=unexpected)
            assert result["navigation"] == "matched" and "new" in result["untrusted_text"]
            assert tools.run_in_browser(browser, "Read Event Loop docs", start, browse=fallback) == "fallback"
            assert tools.run_in_browser(browser, task + "s", start, browse=fallback) == "fallback"
            pages["/chapter-7/"] = "<h1>Event Loop - unrelated</h1>"
            assert tools.run_in_browser(browser, task, start, browse=fallback) == "fallback"
            pages["/"] = menu.replace("chapter-7", "chapter-8")
            requests.clear()
            assert tools.run_in_browser(browser, task, start, browse=fallback) == "fallback"
            assert requests == ["/"]
        browser.close()


def test_page_alias_is_bound_to_a_single_subject_link_and_primary_heading():
    with local_journey() as (catalog, _, pages, requests), sync_playwright() as pw:
        start = min(catalog, key=len)
        pages.update({"/": '<a href="/guide">Overview</a>', "/guide": "<h1>Getting Started</h1>"})
        browser = pw.chromium.launch()
        task = "Open Getting Started"

        def browse(task, url, visit):
            page = visit.open(start + "guide")
            return {"status": "observation", "url": page.url, "truncated": False}

        with discovery_tools(start) as tools:
            tools.run_in_browser(browser, task, start, browse=browse)
            assert requests == ["/", "/guide"] * 2
            pages["/guide"] += "<p>updated</p>"
            result = tools.run_in_browser(browser, task, start, browse=lambda *_: pytest.fail("expected replay"))
            assert "updated" in result["untrusted_text"]
            requests.clear()
            fallback = lambda *_: "fallback"  # noqa: E731
            assert tools.run_in_browser(browser, "Open Something Else", start, browse=fallback) == "fallback"
            assert requests == ["/"]
            pages["/guide"] += "<h1>Another heading</h1>"
            assert tools.run_in_browser(browser, task, start, browse=fallback) == "fallback"
            requests.clear()
            pages["/"] = '<a href="/other">Overview</a>'
            assert tools.run_in_browser(browser, task, start, browse=fallback) == "fallback"
            assert requests == ["/"]
        browser.close()


def test_discovery_never_trusts_a_callback_or_a_stale_demonstration():
    with local_journey() as (catalog, _, pages, requests), sync_playwright() as pw:
        start = min(catalog, key=len)
        pages["/"] = '<a href="/docs/alpha">Alpha</a>'
        browser = pw.chromium.launch()
        with discovery_tools(start) as tools:
            for case in ("abstain", "wrong-url", "truncated", "hidden", "long", "changed", "redirect"):
                requests.clear()
                pages["/docs/alpha"] = "<h1>Alpha</h1>"
                if case == "hidden":
                    pages["/docs/alpha"] = "<h1 hidden>Alpha</h1><h1>Other</h1>"
                if case == "long":
                    pages["/docs/alpha"] += "x" * 8001

                def browse(task, url, visit):
                    page = visit.open(start + "docs/alpha")
                    if case == "changed":
                        pages["/docs/alpha"] = "<h1>Different</h1>"
                    if case == "redirect":
                        pages["/docs/alpha"] = "redirect"
                    return {"status": "unsure" if case == "abstain" else "observation",
                            "url": start if case == "wrong-url" else page.url, "truncated": case == "truncated"}

                tools.run_in_browser(browser, "Read Alpha docs", start, browse=browse)
                assert requests == ["/", "/docs/alpha"] * (2 if case in {"changed", "redirect"} else 1)
                assert not tools.layouts.familiar_links(())
        assert not browser.contexts
        browser.close()


def test_discovery_warm_drift_yields_the_live_menu_without_guessing(workflow_database):
    with local_journey() as (catalog, _, pages, requests), sync_playwright() as pw:
        start = min(catalog, key=len)
        pages.update({"/shop": '<a href="/project/alpha/">Alpha</a>',
                      "/project/alpha/": "<h1>Alpha 1.0</h1>"})
        browser = pw.chromium.launch()
        with discovery_tools(start, workflow_database, tenant=secrets.token_hex(16)) as tools:
            def browse(task, url, visit):
                visit.page.get_by_text("Store").click()
                visit.page.get_by_text("Alpha").click()
                return {"status": "observation", "url": visit.page.url, "truncated": False}

            task = "Get latest version of Alpha"
            tools.run_in_browser(browser, task, start, browse=browse)
            pages["/project/alpha/"] = "<h1>Alpha 2.1</h1>"
            fresh = tools.run_in_browser(browser, task, start, browse=lambda *_: pytest.fail("expected replay"))
            assert fresh["untrusted_text"] == "Alpha 2.1"
            pages["/shop"] += '<a href="/other">Alpha</a>'
            requests.clear()
            assert tools.run_in_browser(browser, task, start, browse=lambda t, u, v: v.page.url) == start + "shop"
            assert requests == ["/", "/shop"]
            pages["/"] = '<a href="/other">Store</a>'
            requests.clear()
            for subject in ("Alpha", "Beta", "Gamma"):
                assert tools.run_in_browser(browser, f"Get latest version of {subject}", start,
                                            browse=lambda t, u, v: v.page.url) == start
            assert requests == ["/"] * 3 and not tools.layouts.familiar_links(())
        browser.close()


def test_discovery_rechecks_one_rename_and_a_live_shortcut_without_guessing_urls():
    with local_journey() as (catalog, _, pages, requests), sync_playwright() as pw:
        start = min(catalog, key=len)
        pages.update({"/list": '<a href="/items/alpha">Alpha</a>', "/items/alpha": "<h1>Alpha</h1>Old"})
        browser = pw.chromium.launch()
        with discovery_tools(start) as tools:
            task = "Open product Alpha"

            def learn(task, url, visit):
                for label in ("Store", "Catalog", "Alpha"):
                    visit.page.get_by_text(label, exact=True).click()
                return {"status": "observation", "url": visit.page.url, "truncated": False}

            def run():
                return tools.run_in_browser(browser, task, start, browse=lambda t, u, v: v.page.url)

            tools.run_in_browser(browser, task, start, browse=learn)
            pages["/"] = '<a href="/shop">Browse</a><a href="/other">Store</a>'
            requests.clear()
            assert run() == start and requests == ["/"]
            pages["/"] = '<a href="/shop">Browse</a>'
            pages["/shop"] = '<a href="/list">Products</a>'
            # Use another subject so two failed attempts don't cool down Alpha.
            assert tools.run_in_browser(browser, "Open product Beta", start,
                                        browse=lambda t, u, v: v.page.url) == start + "shop"
            pages["/shop"] = '<a href="/list">Catalog</a>'
            requests.clear()
            assert run()["navigation"] == "renamed"
            assert requests == ["/", "/shop", "/list", "/items/alpha"] * 2
            assert run()["navigation"] == "matched"
            pages["/"] += '<a href="/items/alpha">Alpha</a>'
            requests.clear()
            assert run()["navigation"] == "shortened"
            assert requests == ["/", "/items/alpha"] * 2
            pages["/items/alpha"] = "<h1>Alpha</h1>Fresh"
            requests.clear()
            assert "Fresh" in run()["untrusted_text"]
            assert requests == ["/", "/items/alpha"]
            pages["/"] = '<a href="/shop">Browse</a>'
            requests.clear()
            assert run() == start and requests == ["/"]
        browser.close()


def test_discovery_repair_must_survive_an_independent_strict_walk():
    with local_journey() as (catalog, _, pages, requests), sync_playwright() as pw:
        start = min(catalog, key=len)
        pages["/shop"] = '<a href="/items/alpha">Alpha</a>'
        pages["/items/alpha"] = "<h1>Alpha</h1>"
        browser = pw.chromium.launch()
        with discovery_tools(start) as tools:
            task = "Open product Alpha"

            def learn(task, url, visit):
                visit.open(start + "shop")
                page = visit.open(start + "items/alpha")
                return {"status": "observation", "url": page.url, "truncated": False}

            tools.run_in_browser(browser, task, start, browse=learn)
            original = tools.layouts.familiar_links(())
            requests.clear()
            pages["/"] = lambda: ('<a href="/shop">Browse</a>' if requests.count("/") == 1
                                  else '<a href="/shop">Explore</a>')
            result = tools.run_in_browser(browser, task, start, browse=lambda *_: pytest.fail("not a new demo"))
            assert result["status"] == "unsure"
            assert requests == ["/", "/shop", "/items/alpha", "/"]
            assert original and tools.layouts.familiar_links(()) == original
            pages["/"] = '<a href="/shop">Store</a>'
            pages["/items/alpha"] = '<h1 aria-label="Beta">Alpha</h1>'
            assert tools.run_in_browser(browser, task, start, browse=lambda *_: "caller") == "caller"
        browser.close()


def test_discovery_link_exhaustion_is_advisory_and_rejects_other_routes():
    with local_journey() as (catalog, _, pages, requests), sync_playwright() as pw:
        start = min(catalog, key=len)
        pages.update({"/": '<a href="/docs/alpha">Alpha</a>', "/docs/alpha": "<h1>Alpha</h1>"})
        browser = pw.chromium.launch()
        with discovery_tools(start) as tools:
            def learn(task, url, visit):
                visit.page.get_by_text("Alpha").click()
                return {"status": "observation", "url": visit.page.url, "truncated": False}

            def handoff(task, url, visit):
                assert visit.page.url == start
                return visit.no_applicable_link

            tools.run_in_browser(browser, "Read Alpha docs", start, browse=learn)
            requests.clear()
            assert tools.run_in_browser(browser, "Read Beta docs", start, browse=handoff) is True
            for name, extra in (("Gamma", '<a href="/next">More</a>'), ("Delta", '<a href="/docs/delta">Other</a>'),
                                ("Omega", '<a href="/other">Omega</a>')):
                pages["/"] = '<a href="/docs/alpha">Alpha</a>' + extra
                assert tools.run_in_browser(browser, f"Read {name} docs", start, browse=handoff) is False
            assert requests == ["/"] * 4
        browser.close()


def test_rejected_render_can_only_hand_off_to_an_explicit_untracked_caller():
    with local_journey() as (catalog, _, pages, requests), sync_playwright() as pw:
        start = min(catalog, key=len)
        pages["/"] = '<div role="feed">News</div><a href="/docs/alpha">Alpha</a>'
        browser = pw.chromium.launch()
        served = []

        def serve(route):
            served.append(route.request.url)
            route.fulfill(content_type="text/html", body="<h1>Alpha</h1>")

        def browse(task, url, visit):
            assert not visit.valid and visit.page.url == start
            visit.page.get_by_text("Alpha", exact=True).click()
            assert not visit.destination()
            return {"status": "observation", "url": visit.page.url, "truncated": False}

        with discovery_tools(start, background=True) as tools:
            task = "Open documentation for Alpha"
            assert tools.run_in_browser(browser, task, start, browse=browse)["status"] == "unsure"
            requests.clear()
            result = tools.run_in_browser(browser, task, start, browse=browse, fallback_route=serve)
            assert result["url"] == start + "docs/alpha" and requests == ["/"]
            assert served == [start + "docs/alpha"] and tools.learning_stats["submitted"] == 0
            pages["/"] = '<input type="password">'
            assert tools.run_in_browser(browser, task, start, browse=browse, fallback_route=serve)["status"] == "unsure"
        browser.close()


def test_caller_can_continue_public_navigation_without_learning_unbound_edges():
    with local_journey() as (catalog, _, pages, requests), sync_playwright() as pw:
        start = min(catalog, key=len)
        pages.update({"/": '<a href="/guide">Guide</a>', "/guide": "<h1>Guide</h1>",
                      "/docs/alpha": "<h1>Alpha docs</h1>"})
        browser = pw.chromium.launch()
        served = []

        def serve(route):
            served.append(route.request.url)
            route.fulfill(content_type="text/html", body=pages["/docs/alpha"])

        def browse(task, url, visit):
            page = visit.page
            page.goto(start + "docs/alpha")
            assert page.locator("h1").inner_text() == "Alpha docs"
            return {"status": "observation", "url": page.url, "truncated": False}

        with discovery_tools(start, background=True) as tools:
            result = tools.run_in_browser(browser, "Read Alpha docs", start, browse=browse, fallback_route=serve)
            assert result["status"] == "observation" and served == [start + "docs/alpha"]
            assert tools.drain_learning() and tools.learning_stats["published"] == 0
            assert requests == ["/"]

            def blocked(task, url, visit):
                with pytest.raises(PlaywrightError):
                    visit.page.goto(start + "delete")

            tools.run_in_browser(browser, "Read Alpha docs", start, browse=blocked, fallback_route=serve)
            assert served == [start + "docs/alpha"]
        browser.close()


def test_planner_detour_does_not_change_caller_start_or_disable_valid_demonstration():
    with local_journey() as (catalog, _, pages, requests), sync_playwright() as pw:
        start = min(catalog, key=len)
        pages.update({"/": '<a href="/wrong">Help</a><a href="/list">Index</a>',
                      "/wrong": "<h1>Help</h1>", "/list": '<a href="/docs/alpha">Alpha</a>',
                      "/docs/alpha": "<h1>Alpha docs</h1>"})
        browser = pw.chromium.launch()

        def browse(task, url, visit):
            assert visit.page.url == start and visit.marks == ()
            visit.page.get_by_text("Index").click()
            visit.page.get_by_text("Alpha").click()
            return {"status": "observation", "url": visit.page.url, "truncated": False}

        def unexpected(*_):
            pytest.fail("an exact live path should stay learnable")

        with discovery_tools(start) as tools:
            tools.run_in_browser(browser, "Read Alpha docs", start, browse=browse, fallback_route=unexpected,
                                 choose_link=lambda task, labels: labels.index("Help"))
            assert requests == ["/", "/wrong", "/list", "/docs/alpha", "/", "/list", "/docs/alpha"]
            result = tools.run_in_browser(browser, "Read Alpha docs", start, browse=unexpected, fallback_route=unexpected)
            assert result["navigation"] == "matched"
        browser.close()


def test_discovery_blocks_nonpublic_unlinked_and_ambiguous_requests():
    with local_journey() as (catalog, _, pages, requests), sync_playwright() as pw:
        start = min(catalog, key=len) + "docs/"
        browser = pw.chromium.launch()
        with discovery_tools(start) as tools:
            for href in ("/other", "/docs/account", "/docs/delete", "/docs/item?secret=x", "/docs/checkout",
                         "/docs/unlinked", "/docs/ambiguous", start.replace("127.0.0.1", "localhost") + "other"):
                pages["/docs/"] = f'<a href="{href}">About</a>'
                if href.endswith("unlinked"):
                    pages["/docs/"] = "<h1>Welcome</h1>"
                if href.endswith("ambiguous"):
                    pages["/docs/"] += '<a href="/docs/other">About</a>'

                def browse(task, url, visit):
                    with pytest.raises(PlaywrightError, match="ERR_FAILED|ERR_ABORTED|NS_ERROR_FAILURE"):
                        visit.page.goto(urljoin(start, href))
                    return "caller"

                assert tools.run_in_browser(browser, "Read Alpha docs", start, browse=browse) == "caller"
            assert requests == ["/docs/"] * 8
            pages["/docs/"] = "<h1>Welcome back</h1>"
            assert tools.run_in_browser(browser, "Read Alpha docs", start, browse=browse)["status"] == "unsure"
            assert not tools.layouts.familiar_links(())
        browser.close()


def test_document_index_is_a_hint_not_destination_proof():
    with local_journey() as (catalog, _, pages, requests):
        start = min(catalog, key=len)
        pages.update({"/": '<a href="/guide/index.html">Other reference</a>'
                           '<a href="/library/index.html">Library reference</a>',
                      "/guide/index.html": "<h1>Other</h1>",
                      "/library/index.html": '<a href="/library/alpha.html">Alpha</a>',
                      "/library/alpha.html": "<h1>Wrong page</h1>"})
        urls = frozenset(start + path[1:] for path in pages)
        owner = tenant_id("docs")
        with closing(VerifiedTools(LayoutStore(":memory:", owner), PrivateTraces(owner, local=MemoryStore(":memory:")),
                                   urls=urls, allow_local=True, learn_journeys=True)) as tools:
            assert tools.run("Read Alpha docs", start)["status"] == "unsure"
            assert requests == ["/", "/library/index.html", "/library/alpha.html"]
            pages["/library/alpha.html"] = "<h1>Alpha documentation</h1>"
            assert tools.run("Read Alpha docs", start)["navigation"] == "learned"


def test_real_web_agent_has_no_grading_key_and_never_follows_redirects():
    with local_journey() as (catalog, _, pages, requests):
        start = min(catalog, key=len)
        pages.update({"/": '<a href="/shop">Explore</a>', "/shop": "redirect", "/other": "<h1>Example</h1>"})

        class First:
            async def select(self, task, choices):
                return choices[0]

        async def exercise_browser():
            async with async_playwright() as pw:
                browser = await pw.chromium.launch()
                result = await browser_navigate(browser, First(), start, "Open Example", "Example", catalog)
                assert result.get("error") and requests == ["/", "/shop"]
                pages["/shop"] = "<h1>Example</h1>Fresh proof"
                result = await browser_navigate(browser, First(), start, "Open Example", "Example", catalog)
                assert grade(result, start + "shop", "Fresh proof") == "fresh"
                assert grade(result, start + "other", "Fresh proof") == "wrong"
                assert grade(result, None, None) == "wrong"
                assert grade(result, start + "shop", "Missing proof") == "unproven"
                assert grade({"status": "unresolved"}, None, None) == "unresolved"
                await browser.close()

        asyncio.run(exercise_browser())
