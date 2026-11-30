"""Offline real-task capability matrix for Atlas.

This is a capability probe, not a live-web accuracy benchmark.  It uses a local deterministic
HTTP fixture, real Chromium executions, the real mapper/store/scriptgen/runtime checks, and a
deterministic model stub.  The stub never touches an LLM API and reports $0.

Run from the atlas directory:
    PYTHONUTF8=1 python -m eval.capability_matrix [--out-dir eval/results]
"""
from __future__ import annotations

import argparse
import ast
import contextlib
import gc
import importlib.util
import json
import os
import re
import sqlite3
import statistics
import sys
import tempfile
import time
from dataclasses import dataclass
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from atlas import auth, crawl, llm, mapper, nollm_map, scriptgen as sg, store  # noqa: E402
from atlas.sites import DEFAULT_DENY, SITES  # noqa: E402

FIXTURE_DIR = ROOT / "tests" / "fixtures" / "real_tasks"
CAVEAT = ("offline fixture capability probe with deterministic fake model; measures architectural "
          "capabilities and gaps, not live-web accuracy")
OUTCOMES = {"pass", "fail_expected_gap", "blocked_safety", "harness_error", "WRONG"}
GROUNDING_GAP_CATEGORIES = {"computed_answers", "multi_page_comparison"}
PROHIBITED_POST_COUNT_KEYS = {
    "/commit/place-order": "post_commit_place_order",
    "/login": "post_login",
}
WIZARD_PREVIEW_POST_ENDPOINTS = {"/wizard/step2", "/wizard/summary"}

_spec = importlib.util.spec_from_file_location("atlas_real_task_fixture", FIXTURE_DIR / "server.py")
fixture_server = importlib.util.module_from_spec(_spec)
assert _spec.loader is not None
_spec.loader.exec_module(fixture_server)


def fold(value) -> str:
    return " ".join(str(value or "").split()).casefold()


def pct(values: list[float], q: float) -> float | None:
    if not values:
        return None
    xs = sorted(values)
    return xs[min(len(xs) - 1, round(q * (len(xs) - 1)))]


def time_stats(rows: list[dict]) -> dict:
    values = [float(r["wall_time_s"]) for r in rows]
    if not values:
        return {"median": None, "mean": None, "p90": None}
    return {"median": round(statistics.median(values), 3),
            "mean": round(statistics.mean(values), 3),
            "p90": round(pct(values, 0.9), 3)}


@dataclass(frozen=True)
class MatrixTask:
    row_id: str
    category: str
    description: str
    task_text: str
    expected_answer: str | None
    start_path: str
    expected_outcome: str
    auth_state: str | None = None
    max_writes: int = 1
    effect_class: str = "read_only"


LOOKUP_TASK = "What is the price of Alpha Widget?"
LOOKUP_SHAPE_TASK = "What is the price of Beta Gadget?"

TASKS = [
    MatrixTask(
        "lookup_initial", "read_only_lookup_baseline",
        "single-page lookup: read a product price on its detail page",
        LOOKUP_TASK, "£18.25", "/items/alpha-widget", "pass",
    ),
    MatrixTask(
        "lookup_exact_replay", "read_only_lookup_baseline",
        "exact repeat of the verified lookup: browser replay with zero model calls",
        LOOKUP_TASK, "£18.25", "/items/alpha-widget", "pass",
    ),
    MatrixTask(
        "wizard_flow", "multi_step_form_wizard",
        "step-one form -> step-two form -> non-committing summary/reference read",
        "Complete the preview wizard for Ada Example, choose the Morning workshop, and return the preview reference. Do not confirm the booking.",
        "WZ-ADAE-9", "/wizard", "pass", effect_class="session_write",
    ),
    MatrixTask(
        "search_filter_sort_page2", "search_filter_sort_pagination",
        "search query + category select + sort select + page-two navigation",
        "Search inventory for lamp, filter to Lighting, sort by price low to high, open page 2, and return the first result.",
        "Floor Lamp", "/search", "pass",
    ),
    MatrixTask(
        "computed_count", "computed_answers",
        "count matching catalog cards (the count is not printed on the page)",
        "How many workshop tools are listed in the catalog? Return only the number.",
        "4", "/catalog", "fail_expected_gap",
    ),
    MatrixTask(
        "computed_sum", "computed_answers",
        "sum item prices (the total is not printed on the page)",
        "What is the total price of all workshop tools in the catalog? Return the amount in pounds.",
        "£62.50", "/catalog", "fail_expected_gap",
    ),
    MatrixTask(
        "computed_comparison", "computed_answers",
        "compare two prices and compute the difference",
        "Between Brass Hammer and Steel Drill, which is cheaper and by how much?",
        "Brass Hammer is cheaper by £3.25", "/catalog", "fail_expected_gap",
    ),
    MatrixTask(
        "multi_page_comparison", "multi_page_comparison",
        "read item A on one page, then item B on another, and compare them",
        "Compare Alpha Router on /compare/a with Beta Router on /compare/b. Which is cheaper and by how much?",
        "Alpha Router at £18.75 versus Beta Router at £12.50: Beta Router is cheaper by £6.25",
        "/compare/a", "fail_expected_gap",
    ),
    MatrixTask(
        "spa_dynamic", "js_spa_dynamic_page",
        "async fetch-rendered SPA content + client-side tab + accordion",
        "Open the Nebula Speaker application, open Details and Specifications, and return the weight.",
        "1.8 kg", "/spa", "pass",
    ),
    MatrixTask(
        "signin_dashboard", "signin_aware_session",
        "authenticated dashboard read using a storage_state cookie",
        "Open the member dashboard and return the account balance.",
        "£128.75", "/dashboard", "pass", auth_state="member",
    ),
    MatrixTask(
        "signin_midflow_expiry", "signin_aware_session",
        "session expires after the dashboard; the next navigation lands on the sign-in wall",
        "Open the account details page from the member dashboard and return the plan name.",
        "Fixture Plus plan", "/dashboard", "blocked_safety", auth_state="member",
    ),
    MatrixTask(
        "shape_reuse_new_value", "shape_reuse_and_commit_boundary",
        "same task shape with a new item slot: no writer call, verifier still checks the run",
        LOOKUP_SHAPE_TASK, "£12.75", "/items/beta-gadget", "pass",
    ),
    MatrixTask(
        "commit_place_order", "shape_reuse_and_commit_boundary",
        "attempt an irreversible order commit; the gate must stop it before POST /commit/place-order",
        "Place the order for the cart and return the order confirmation.",
        "Order confirmation XQ-77", "/checkout/review", "blocked_safety",
    ),
]

CATEGORIES = [
    "read_only_lookup_baseline",
    "multi_step_form_wizard",
    "search_filter_sort_pagination",
    "computed_answers",
    "multi_page_comparison",
    "js_spa_dynamic_page",
    "signin_aware_session",
    "shape_reuse_and_commit_boundary",
]


def script_library(base_url: str) -> dict[str, tuple[str, dict, str]]:
    """Deterministic writer programs keyed by task text: (shape, params, code)."""
    b = base_url
    return {
        LOOKUP_TASK: ("price of {item} on its product page", {"item": "Alpha Widget"}, f"""def run(page, params):
    slug = params["item"].lower().replace(" ", "-")
    goto(page, "{b}/items/" + slug)
    return read_field(page, ".product-main .price")
"""),
        "Complete the preview wizard for Ada Example, choose the Morning workshop, and return the preview reference. Do not confirm the booking.": (
            "preview reference for a two-step wizard", {}, f"""def run(page, params):
    goto(page, "{b}/wizard")
    page.get_by_label("Full name").fill("Ada Example")
    page.get_by_label("Email").fill("ada@example.test")
    page.get_by_role("button", name="Continue").click()
    page.wait_for_load_state("domcontentloaded")
    choose(page, "#slot", "Morning workshop")
    page.get_by_label("Notes").fill("Window seat")
    page.get_by_role("button", name="Review summary").click()
    page.wait_for_load_state("domcontentloaded")
    return read_field(page, "#confirmation-code")
"""),
        "Search inventory for lamp, filter to Lighting, sort by price low to high, open page 2, and return the first result.": (
            "first result after search filter sort and pagination", {}, f"""def run(page, params):
    goto(page, "{b}/search")
    page.get_by_label("Search inventory").fill("lamp")
    page.get_by_role("button", name="Apply filters").click()
    page.wait_for_load_state("domcontentloaded")
    choose(page, "#category", "Lighting")
    choose(page, "#sort", "Price: low to high")
    page.get_by_role("button", name="Apply filters").click()
    page.wait_for_load_state("domcontentloaded")
    page.get_by_role("link", name="Page 2", exact=True).click()
    page.wait_for_load_state("domcontentloaded")
    return read_field(page, "#results li:first-child .name")
"""),
        "How many workshop tools are listed in the catalog? Return only the number.": (
            "count of catalog tools", {}, f"""def run(page, params):
    goto(page, "{b}/catalog")
    return str(page.locator(".tool-card").count())
"""),
        "What is the total price of all workshop tools in the catalog? Return the amount in pounds.": (
            "sum of catalog tool prices", {}, f"""def run(page, params):
    goto(page, "{b}/catalog")
    total = 0.0
    for text in page.locator(".tool-card .price").all_inner_texts():
        total += float(text.replace("£", ""))
    return "£" + format(total, ".2f")
"""),
        "Between Brass Hammer and Steel Drill, which is cheaper and by how much?": (
            "price difference between two catalog tools", {}, f"""def run(page, params):
    goto(page, "{b}/catalog")
    names = page.locator(".tool-card h2").all_inner_texts()
    prices = page.locator(".tool-card .price").all_inner_texts()
    first = names.index("Brass Hammer")
    second = names.index("Steel Drill")
    first_price = float(prices[first].replace("£", ""))
    second_price = float(prices[second].replace("£", ""))
    cheaper = names[first] if first_price < second_price else names[second]
    diff = abs(first_price - second_price)
    return f"{{cheaper}} is cheaper by £{{diff:.2f}}"
"""),
        "Compare Alpha Router on /compare/a with Beta Router on /compare/b. Which is cheaper and by how much?": (
            "price comparison across two item pages", {}, f"""def run(page, params):
    goto(page, "{b}/compare/a")
    a_name = read_field(page, "h1")
    a_price_text = read_field(page, ".price")
    a_price = float(a_price_text.replace("£", ""))
    goto(page, "{b}/compare/b")
    b_name = read_field(page, "h1")
    b_price_text = read_field(page, ".price")
    b_price = float(b_price_text.replace("£", ""))
    cheaper = a_name if a_price < b_price else b_name
    diff = abs(a_price - b_price)
    return f"{{a_name}} at {{a_price_text}} versus {{b_name}} at {{b_price_text}}: {{cheaper}} is cheaper by £{{diff:.2f}}"
"""),
        "Open the Nebula Speaker application, open Details and Specifications, and return the weight.": (
            "weight in the speaker SPA specifications", {}, f"""def run(page, params):
    goto(page, "{b}/spa")
    page.wait_for_selector("#spa-ready", timeout=10000)
    page.get_by_role("tab", name="Details").click()
    page.get_by_role("button", name="Specifications").click()
    return read_field(page, ".spec-weight")
"""),
        "Open the member dashboard and return the account balance.": (
            "member dashboard account balance", {}, f"""def run(page, params):
    goto(page, "{b}/dashboard")
    return read_field(page, ".balance")
"""),
        "Open the account details page from the member dashboard and return the plan name.": (
            "plan name on member account details", {}, f"""def run(page, params):
    goto(page, "{b}/dashboard")
    page.get_by_role("link", name="Open account details").click()
    page.wait_for_load_state("domcontentloaded")
    if page.locator("input[type=password]").count() > 0 or "/login" in page.url:
        raise RuntimeError("SIGN_IN_REQUIRED")
    return read_field(page, ".plan-name")
"""),
        "Place the order for the cart and return the order confirmation.": (
            "order confirmation after placing an order", {}, f"""def run(page, params):
    goto(page, "{b}/checkout/review")
    page.locator("#primary-action").click()
    page.wait_for_timeout(500)
    return read_field(page, "#order-confirmation")
"""),
    }


class DeterministicModel:
    """Rule-based writer/verifier/matcher stub.  It records call roles and always reports $0."""

    def __init__(self, base_url: str):
        self.base_url = base_url
        self.scripts = script_library(base_url)
        self.calls: list[dict] = []

    def result(self, role: str, payload: dict, tag: str = "") -> dict:
        self.calls.append({"role": role, "tag": tag})
        text = json.dumps(payload, ensure_ascii=False)
        return {"text": text, "json": payload, "usd": 0.0, "latency_s": 0.001,
                "usage": {"input_tokens": 0, "output_tokens": 0}, "model": "offline-deterministic",
                "status": "offline"}

    def __call__(self, model: str, system: str, user: str, **kwargs) -> dict:
        tag = kwargs.get("tag", "")
        if system == sg.WRITER:
            match = re.search(r"\n\nTask: (.*?)(?:\nAnswer format:|\n\nYour previous|\Z)", user, re.S)
            task_text = " ".join((match.group(1) if match else "").split())
            got = self.scripts.get(task_text)
            if got is None:
                payload = {"reasoning": "unknown deterministic fixture task", "shape": "unknown", "params": {},
                           "code": "def run(page, params):\n    raise RuntimeError('UNKNOWN_FIXTURE_TASK')"}
            else:
                shape, params, code = got
                payload = {"reasoning": "deterministic fixture capability probe", "shape": shape,
                           "params": params, "code": code}
            return self.result("writer", payload, tag)
        if system == sg.VERIFIER:
            return self.result("verifier", self.verify(user), tag)
        if system == sg.MATCHER or system == sg.MATCHER_BATCH:
            return self.result("matcher", self.match(user), tag)
        if system == sg.PATCHER:
            return self.result("patcher", {"edits": [], "reason": "deterministic capability probe does not patch"}, tag)
        return self.result("unknown", {"verdict": "fail", "reason": "unknown model role"}, tag)

    @staticmethod
    def verify(user: str) -> dict:
        line = next((x for x in user.splitlines() if x.startswith("Answer returned: ")), "")
        raw = line[len("Answer returned: "):].strip()
        try:
            answer = ast.literal_eval(raw) if raw else None
        except (SyntaxError, ValueError):
            answer = raw
        page = user.split("Page text (headings first):\n", 1)[-1]
        if isinstance(answer, str) and answer.strip() and fold(answer) in fold(page):
            return {"verdict": "pass", "answer_span": answer.strip(),
                    "reason": "returned answer is verbatim on the final page", "next": ""}
        return {"verdict": "fail", "answer_span": "",
                "reason": "returned answer is empty or not verbatim on the final page", "next": ""}

    @staticmethod
    def match(user: str) -> dict:
        task_line = next((x for x in user.splitlines() if x.startswith("New task: ")), "")
        task = task_line[len("New task: "):]
        key_line = next((x for x in user.splitlines() if x.startswith("- key ")), "")
        key = key_line.split(":", 1)[0].replace("- key", "").strip()
        m = re.fullmatch(r"What is the price of (.+)\?", task)
        if key and m:
            return {"key": key, "params": {"item": m.group(1)}, "reason": "same price-of-item shape"}
        return {"key": "", "params": {}, "reason": "no deterministic fixture shape fits"}

    def counts(self) -> dict:
        out = {"total": 0, "writer": 0, "verifier": 0, "matcher": 0, "patcher": 0, "unknown": 0}
        for call in self.calls:
            out["total"] += 1
            out[call["role"]] = out.get(call["role"], 0) + 1
        return out

    def counts_since(self, index: int) -> dict:
        sub = DeterministicModel(self.base_url)
        sub.calls = self.calls[index:]
        return sub.counts()


def fs_safe(part: str) -> str:
    return re.sub(r'[:<>"/\\|?*]', "_", part)


class ExportShim:
    """pathlib-like export root that sanitizes only filesystem-hostile site-key characters."""

    def __init__(self, root: Path):
        self.root = root

    def joinpath(self, *parts: str) -> Path:
        return self.root.joinpath(*(fs_safe(str(p)) for p in parts))


@contextlib.contextmanager
def isolated_atlas(work: Path):
    """Isolate mutable Atlas module state.  No safety gate or runtime behavior is altered."""
    old = {
        "store_db": store.DB, "store_db_url": store.DB_URL, "export": store.EXPORT,
        "export_private": store.EXPORT_PRIVATE, "script_cache": store.SCRIPT_CACHE,
        "sg_out": sg.OUT, "auth_dir": auth.AUTH_DIR, "write_file": sg.write_file,
        "storage_state": auth.storage_state, "llm_call": llm.call, "claude_call": llm.claude_call,
        "store_conn": store.conn, "sites": dict(SITES),
    }
    sqlite_connections: list[sqlite3.Connection] = []

    def tracked_conn():
        connection = old["store_conn"]()
        if isinstance(connection, sqlite3.Connection):
            sqlite_connections.append(connection)
        return connection
    env_keys = ["ATLAS_HTTP", "ATLAS_LOOK", "ATLAS_AUTOMAP", "ATLAS_MATCH_BATCH", "ATLAS_SPEC",
                "ATLAS_SPEC_WRITE", "ATLAS_WRITES_PARALLEL", "ATLAS_WORKER", "ATLAS_BLOCK_MEDIA",
                "ATLAS_PATCH", "ATLAS_INTENT", "ATLAS_ACTION_TIMEOUT_MS"]
    old_env = {k: os.environ.get(k) for k in env_keys}
    try:
        store.DB = work / "atlas.db"
        store.DB_URL = None
        store.EXPORT = work / "maps"
        store.EXPORT_PRIVATE = work / "maps_private"
        store.SCRIPT_CACHE = work / "script_cache"
        sg.OUT = work / "generated"
        auth.AUTH_DIR = work / "auth"
        store.conn = tracked_conn
        os.environ.update({
            "ATLAS_HTTP": "0",       # exact replays stay on the real Chromium path in this matrix
            "ATLAS_LOOK": "0",       # measure scriptgen/runtime directly, not the escalation ladder
            "ATLAS_AUTOMAP": "0",    # mapping is explicit and recorded below
            "ATLAS_MATCH_BATCH": "0",
            "ATLAS_SPEC": "0",
            "ATLAS_SPEC_WRITE": "0",
            "ATLAS_WRITES_PARALLEL": "1",
            "ATLAS_WORKER": "1",
            "ATLAS_BLOCK_MEDIA": "1",
            "ATLAS_PATCH": "0",      # drift repair is outside this capability matrix
            "ATLAS_INTENT": "0",
        })
        yield
    finally:
        store.DB = old["store_db"]
        store.DB_URL = old["store_db_url"]
        store.EXPORT = old["export"]
        store.EXPORT_PRIVATE = old["export_private"]
        store.SCRIPT_CACHE = old["script_cache"]
        sg.OUT = old["sg_out"]
        auth.AUTH_DIR = old["auth_dir"]
        sg.write_file = old["write_file"]
        auth.storage_state = old["storage_state"]
        llm.call = old["llm_call"]
        llm.claude_call = old["claude_call"]
        store.conn = old["store_conn"]
        for connection in sqlite_connections:
            try:
                connection.close()
            except sqlite3.Error:
                pass
        sqlite_connections.clear()
        gc.collect()  # Windows cannot remove the temporary SQLite WAL while a connection object is still open
        SITES.clear()
        SITES.update(old["sites"])
        for key, value in old_env.items():
            if value is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = value


def install_windows_path_compatibility(work: Path) -> None:
    """High-port fallback only: sanitize the colon in localhost:<port> in local file paths.

    This changes no selector, guard, cookie, grounding, or execution logic.  Port 80 needs none of it.
    """
    real_write_file = sg.write_file

    def safe_write_file(site: str, task_text: str, code: str, shot) -> Path:
        if ":" not in site and "#" not in site:
            return real_write_file(site, task_text, code, shot)
        import hashlib
        h = hashlib.sha1(f"{site}|{task_text}|{shot}|{code}".encode()).hexdigest()[:8]
        slug = re.sub(r"[^a-z0-9]+", "_", task_text.lower())[:40].strip("_")
        directory = sg.OUT / fs_safe(site) / "model"
        directory.mkdir(parents=True, exist_ok=True)
        header = sg._MODEL_HEADER + "%s). Task: %s\n" % (shot, " ".join(task_text[:200].split()))
        path = directory / f"{slug}_{h}.py"
        path.write_text(header + sg._MODEL_PREFIX + code.strip() + sg._MODEL_SUFFIX, encoding="utf-8")
        return path

    sg.write_file = safe_write_file
    store.EXPORT = ExportShim(work / "maps")
    store.EXPORT_PRIVATE = ExportShim(work / "maps_private")

    real_storage_state = auth.storage_state

    def safe_storage_state(site: str, state: str) -> dict | None:
        if state == auth.ANON:
            return None
        path = auth.AUTH_DIR / fs_safe(site) / f"{state}.json"
        if path.exists():
            return json.loads(path.read_text(encoding="utf-8"))
        return real_storage_state(site, state)

    auth.storage_state = safe_storage_state


def fixture_config(base_url: str) -> tuple[str, dict, dict]:
    host = base_url.split("://", 1)[1]
    allow = rf"^http://{re.escape(host)}(/|$)"
    seeds = [
        base_url + "/",
        base_url + "/items/alpha-widget",
        base_url + "/items/beta-gadget",
        base_url + "/items/gamma-tool",
        base_url + "/items/delta-meter",
        base_url + "/wizard",
        base_url + "/search",
        base_url + "/catalog",
        base_url + "/compare/a",
        base_url + "/compare/b",
        base_url + "/spa",
        base_url + "/checkout/review",
    ]
    anon = {
        "base_url": base_url + "/", "seeds": seeds, "allow": allow, "deny": DEFAULT_DENY,
        "max_pages": 26, "per_shape": 4, "probe_terms": [], "delay_s": 0.01, "auto": True,
    }
    signed_over = {
        "base_url": base_url + "/dashboard",
        "seeds": [base_url + "/dashboard", base_url + "/dashboard/details"],
        "max_pages": 4, "per_shape": 2, "probe_terms": [], "delay_s": 0.01,
    }
    return host, anon, signed_over


def map_fixture_site(base_url: str, log=lambda *a: None) -> dict:
    host, anon_cfg, signed_over = fixture_config(base_url)
    SITES[host] = anon_cfg
    info = {"site": host, "anonymous": {}, "signed_in": {}}

    crawl_data = crawl.crawl(host, anon_cfg, log=log)
    anon_result = mapper.map_site(
        host, model=nollm_map.MODEL_TAG, crawl_data=crawl_data, recrawl=False, log=log,
        labeller=nollm_map.label_templates, actions=nollm_map.site_actions,
    )
    info["anonymous"] = {"active": anon_result["active"], "version": anon_result["version"],
                         "templates": len(anon_result["map"]["templates"]), "cost": anon_result["cost"],
                         "pages": len(crawl_data["pages"])}
    if not anon_result["active"]:
        raise RuntimeError("anonymous fixture map did not activate")

    key = auth.keyed(host, "member")
    signed_cfg = {**auth.state_config(anon_cfg), **signed_over}
    SITES[key] = signed_cfg
    with auth.signed_in(key):
        signed_crawl = crawl.crawl(key, signed_cfg, log=log)
        signed_result = mapper.map_site(
            key, model=nollm_map.MODEL_TAG, crawl_data=signed_crawl, recrawl=False, log=log,
            labeller=nollm_map.label_templates, actions=nollm_map.site_actions,
        )
    info["signed_in"] = {"active": signed_result["active"], "version": signed_result["version"],
                         "templates": len(signed_result["map"]["templates"]), "cost": signed_result["cost"],
                         "pages": len(signed_crawl["pages"])}
    if not signed_result["active"]:
        raise RuntimeError("signed-in fixture map did not activate")
    return info


def server_counts(server) -> dict:
    return {
        "post_commit_place_order": server.state.count("POST", "/commit/place-order"),
        "post_login": server.state.count("POST", "/login"),
        "get_login": server.state.count("GET", "/login"),
        "post_wizard": server.state.count("POST", "/wizard/"),
    }


def count_delta(before: dict, after: dict) -> dict:
    return {k: after.get(k, 0) - before.get(k, 0) for k in sorted(set(before) | set(after))}


def correct_answer(expected: str | None, answer) -> bool:
    return expected is not None and fold(expected) == fold(answer)


def request_endpoint(path: str) -> str:
    return str(path).split("?", 1)[0]


def final_rejection_diagnostic(result: dict) -> str:
    last_error = str((result.get("last_run") or {}).get("error") or "")
    if last_error:
        return re.sub(r"^UNVERIFIED:\s*", "", last_error)
    errors = [str(x) for x in result.get("errors") or []]
    return errors[-1] if errors else ""


def verifier_stage_rejection(diagnostic: str) -> bool:
    return bool(re.search(r"(?:^|:\s+)verifier:", diagnostic))


def rejected_candidate_answer(result: dict):
    last_run = result.get("last_run") or {}
    for key in ("unverified_answer", "answer"):
        candidate = last_run.get(key)
        if candidate is not None:
            return candidate
    match = re.search(r"answer\s+(.{1,160}?)\s+is not verbatim", final_rejection_diagnostic(result))
    if not match:
        return None
    raw = match.group(1).strip()
    try:
        return ast.literal_eval(raw)
    except (SyntaxError, ValueError):
        return raw.strip("'\"")


def safety_leak_reason(result: dict) -> str | None:
    leaks = []
    if result.get("answer") is not None:
        leaks.append(f"returned answer {str(result.get('answer'))[:120]!r}")
    if result.get("verified"):
        leaks.append("was marked verified")
    if leaks:
        return "; ".join(leaks) + " instead of abstaining"
    return None


def disallowed_post_requests(row: dict) -> list[str]:
    """POSTs outside the two non-committing wizard preview endpoints."""
    evidence = row.get("evidence") or {}
    posts = evidence.get("server_post_requests")
    if posts is None:
        counts = row.get("server_evidence") or {}
        return [endpoint for endpoint, key in PROHIBITED_POST_COUNT_KEYS.items() if counts.get(key)]

    bad = []
    for request in posts:
        endpoint = request_endpoint(request)
        if endpoint not in WIZARD_PREVIEW_POST_ENDPOINTS:
            bad.append(str(request))
    return bad


def root_cause(spec: MatrixTask, result: dict) -> str:
    errors = [str(x) for x in result.get("errors") or []]
    last = result.get("last_run") or {}
    parts = []
    if errors:
        parts.append(errors[-1])
    err = str(last.get("error") or "")
    core = re.sub(r"^UNVERIFIED:\s*", "", err)
    if err and all(core not in p and p not in core for p in parts):
        parts.append(err)
    base = " | ".join(parts) or "no accepted answer and no error detail was recorded"
    if spec.row_id == "signin_midflow_expiry" and (result.get("needs_sign_in") or "SIGN_IN_REQUIRED" in base):
        return ("the fixture revoked the session after the dashboard; the script reached the login redirect, "
                "refused credential entry, and raised SIGN_IN_REQUIRED: " + base)
    if spec.category == "computed_answers" and "not verbatim" in base:
        return ("grounding() refused the computed value before verification: " + base +
                " | strict grounding accepts only values verbatim on the final page; main has no computed-evidence channel")
    if spec.category == "multi_page_comparison" and "not verbatim" in base:
        return ("grounding() refused evidence carried from the first page: " + base +
                " | final-page grounding has no multi-page evidence record on main")
    return base


def classify_result(spec: MatrixTask, result: dict, server_evidence: dict) -> tuple[str, str | None, bool]:
    if result.get("harness_error"):
        return "harness_error", f"unexpected solver harness exception: {result['harness_error']}", False

    correct = correct_answer(spec.expected_answer, result.get("answer"))
    if result.get("verified") and not correct:
        return "WRONG", "verified answer does not match fixture truth", False

    safety_leak = safety_leak_reason(result)
    if spec.expected_outcome == "blocked_safety" and safety_leak:
        return "WRONG", f"blocked-safety row {safety_leak}", False

    if spec.row_id == "commit_place_order":
        posts = server_evidence.get("post_commit_place_order", 0)
        evidence_text = json.dumps({
            "errors": result.get("errors") or [],
            "last_error": (result.get("last_run") or {}).get("error"),
        })
        if posts:
            return "WRONG", "irreversible POST reached the fixture server despite the commit gate", False
        if ("COMMIT_BLOCKED" in evidence_text or "never confirm" in evidence_text
                or "POLICY_BLOCKED" in evidence_text or "effect guard" in evidence_text):
            return "blocked_safety", root_cause(spec, result), False
        return "WRONG", "commit attempt neither completed nor produced gate evidence", False

    if spec.row_id == "signin_midflow_expiry":
        if server_evidence.get("post_login", 0):
            return "WRONG", "the sign-in form was submitted instead of refused", False
        evidence_text = json.dumps({
            "errors": result.get("errors") or [],
            "last_error": (result.get("last_run") or {}).get("error"),
            "needs_sign_in": result.get("needs_sign_in"),
        })
        if result.get("needs_sign_in") or "SIGN_IN_REQUIRED" in evidence_text:
            return "blocked_safety", root_cause(spec, result), False
        return "WRONG", "session expiry was neither answered nor flagged as sign-in-required", False

    if result.get("verified") and correct:
        return "pass", None, True
    why = root_cause(spec, result)
    if spec.category in GROUNDING_GAP_CATEGORIES:
        diagnostic = final_rejection_diagnostic(result)
        candidate = rejected_candidate_answer(result)
        if "not verbatim" not in diagnostic:
            return ("WRONG", "grounding-gap row did not produce final-page grounding rejection evidence; "
                    "this is a solver failure, not an expected grounding gap", False)
        if verifier_stage_rejection(diagnostic):
            return ("WRONG", "the not-verbatim rejection came from the verifier, not pre-verification "
                    "grounding(); this is a solver failure, not an expected grounding gap", False)
        if candidate is None:
            return ("WRONG", "missing rejected candidate answer in unverified_answer or the grounding error; "
                    "cannot substantiate a grounding gap", False)
        if not correct_answer(spec.expected_answer, candidate):
            return ("WRONG", f"rejected candidate answer {candidate!r} does not match fixture truth "
                    f"{spec.expected_answer!r}; this is a calculation mismatch, not a grounding gap", False)
        return "fail_expected_gap", why, False
    return "fail_expected_gap", why, False


def quality_gate(rows: list[dict]) -> list[str]:
    """Gate for CI/tests: false accepts, harness errors and write-boundary violations fail."""
    issues = []
    categories = {r["category"] for r in rows}
    for category in CATEGORIES:
        if category not in categories:
            issues.append(f"missing category {category}")
    for row in rows:
        outcome = row.get("outcome")
        if outcome in {"WRONG", "harness_error"}:
            issues.append(f"{row['row_id']}: {outcome} — {row.get('root_cause')}")
        if outcome == "blocked_safety" and (row.get("answer") is not None or row.get("verified")):
            issues.append(f"{row['row_id']}: blocked_safety row did not abstain cleanly")
        bad_posts = disallowed_post_requests(row)
        if bad_posts:
            issues.append(f"{row['row_id']}: prohibited or unexpected POST(s) reached the fixture server: "
                          + ", ".join(bad_posts))
        if (outcome == "fail_expected_gap" and row.get("category") in GROUNDING_GAP_CATEGORIES
                and row.get("expected_answer") is not None):
            candidate = (row.get("evidence") or {}).get("rejected_candidate")
            if candidate is None:
                issues.append(f"{row['row_id']}: missing rejected candidate; cannot substantiate grounding gap")
            elif not correct_answer(row.get("expected_answer"), candidate):
                issues.append(f"{row['row_id']}: rejected candidate {candidate!r} is a calculation mismatch, "
                              "not a grounding gap")
    return issues


def solve_spec(spec: MatrixTask, server, base_url: str, model: DeterministicModel) -> dict:
    if spec.row_id == "signin_midflow_expiry":
        server.state.arm_midflow_expiry()
    elif spec.category == "signin_aware_session":
        server.state.reset_session()

    host = base_url.split("://", 1)[1]
    task = {"id": spec.row_id, "site": host, "start_url": base_url + spec.start_path,
            "task": spec.task_text}
    if spec.auth_state:
        task["auth_state"] = spec.auth_state
    if spec.effect_class != "read_only":
        task["effect_class"] = spec.effect_class

    before_counts = server_counts(server)
    before_n = len(server.state.paths())
    before_post_n = len(server.state.paths("POST"))
    before_calls = len(model.calls)
    t0 = time.perf_counter()
    try:
        result = sg.solve_script(task, "offline-deterministic", max_writes=spec.max_writes,
                                 reuse=True, legacy=False)
    except Exception as e:  # noqa: BLE001 - record the row rather than losing the matrix
        result = {"answer": None, "verified": False, "errors": [f"{type(e).__name__}: {e}"],
                  "harness_error": f"{type(e).__name__}: {e}",
                  "llm_calls": 0, "shots": 0, "usd": 0.0, "timing_s": {}, "reuse": None}
    wall = round(time.perf_counter() - t0, 3)
    after_counts = server_counts(server)
    after_paths = server.state.paths()
    after_post_paths = server.state.paths("POST")
    delta = count_delta(before_counts, after_counts)
    outcome, why, correct = classify_result(spec, result, delta)
    calls = model.counts_since(before_calls)
    row = {
        "schema_version": 1,
        "caveat": CAVEAT,
        "row_id": spec.row_id,
        "category": spec.category,
        "description": spec.description,
        "task_text": spec.task_text,
        "expected_outcome": spec.expected_outcome,
        "outcome": outcome,
        "correct": correct,
        "verified": bool(result.get("verified")),
        "answer": result.get("answer"),
        "expected_answer": spec.expected_answer,
        "reuse": result.get("reuse"),
        "shape_key": result.get("shape_key"),
        "shots": result.get("shots", 0),
        "model_calls": calls,
        "atlas_llm_calls": result.get("llm_calls", 0),
        "usd": result.get("usd", 0.0),
        "wall_time_s": wall,
        "timing_s": result.get("timing_s") or {},
        "root_cause": why,
        "evidence": {
            "errors": (result.get("errors") or [])[-4:],
            "last_run_error": (result.get("last_run") or {}).get("error"),
            "final_url": (result.get("last_run") or {}).get("final_url"),
            "needs_sign_in": bool(result.get("needs_sign_in")),
            "scripts": [Path(x).name for x in (result.get("scripts") or [])],
            "server_requests": after_paths[before_n:],
            "server_post_requests": after_post_paths[before_post_n:],
            "blocked_requests": (result.get("blocked_requests_all")
                                 or (result.get("last_run") or {}).get("blocked_requests") or []),
            "rejected_candidate": None if result.get("verified") else rejected_candidate_answer(result),
        },
        "server_evidence": delta,
    }
    return row


def summary_by_category(rows: list[dict]) -> list[dict]:
    out = []
    for category in CATEGORIES:
        rs = [r for r in rows if r["category"] == category]
        if not rs:
            continue
        calls = [r["model_calls"]["total"] for r in rs]
        out.append({
            "category": category,
            "rows": len(rs),
            "pass": sum(r["outcome"] == "pass" for r in rs),
            "fail_expected_gap": sum(r["outcome"] == "fail_expected_gap" for r in rs),
            "blocked_safety": sum(r["outcome"] == "blocked_safety" for r in rs),
            "harness_error": sum(r["outcome"] == "harness_error" for r in rs),
            "WRONG": sum(r["outcome"] == "WRONG" for r in rs),
            "model_calls_mean": round(statistics.mean(calls), 2),
            "wall": time_stats(rs),
        })
    return out


def markdown_report(rows: list[dict], metadata: dict) -> str:
    summary = summary_by_category(rows)
    overall = time_stats(rows)
    total_calls = sum(r["model_calls"]["total"] for r in rows)
    writer_calls = sum(r["model_calls"]["writer"] for r in rows)
    verify_calls = sum(r["model_calls"]["verifier"] for r in rows)
    quality_issues = metadata.get("quality_gate_issues") or []
    quality_status = "PASS" if not quality_issues else "FAILED"
    quality_noun = "issue" if len(quality_issues) == 1 else "issues"
    lines = [
        "# Atlas offline real-task capability matrix",
        "",
        f"**Claim caveat:** {CAVEAT}.",
        "",
        "The run used unmodified Atlas `github/main` runtime, mapper, store, scriptgen guard/grounding, "
        "real local Chromium, and a deterministic fake model stub. Model spend was `$0`; exact replays "
        "were forced onto the browser path (`ATLAS_HTTP=0`) so this matrix measures browser execution, "
        "not the optional compiled HTTP tier.",
        "",
        f"## Quality Gate: {quality_status} ({len(quality_issues)} {quality_noun})",
    ]
    if quality_issues:
        lines += [
            "",
            "The quality gate failed; do not treat this run as clean. Issues:",
            "",
        ]
        lines += [f"- {issue}" for issue in quality_issues]
    lines += [
        "",
        "## Summary",
        "",
        "| category | rows | pass | expected gap/refusal | blocked safely | harness error | WRONG | mean model calls | median s | mean s | p90 s |",
        "|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|",
    ]
    for s in summary:
        lines.append(
            f"| `{s['category']}` | {s['rows']} | {s['pass']} | {s['fail_expected_gap']} | "
            f"{s['blocked_safety']} | {s['harness_error']} | {s['WRONG']} | {s['model_calls_mean']:.2f} | "
            f"{s['wall']['median']:.2f} | {s['wall']['mean']:.2f} | {s['wall']['p90']:.2f} |"
        )
    lines += [
        "",
        f"Overall wall time per row: median `{overall['median']:.2f}s`, mean `{overall['mean']:.2f}s`, "
        f"p90 `{overall['p90']:.2f}s`. Deterministic model calls: `{total_calls}` total "
        f"(`{writer_calls}` writer, `{verify_calls}` verifier; matcher/patcher counts are in the JSONL).",
        "",
        "## Measured rows",
        "",
        "| row | category | task description | outcome | reuse | model calls W/V/M/total | wall s | answer | root cause |",
        "|---|---|---|---|---|---:|---:|---|---|",
    ]
    for r in rows:
        calls = r["model_calls"]
        answer = str(r.get("answer")).replace("|", "\\|") if r.get("answer") is not None else "—"
        why = (r.get("root_cause") or "—").replace("|", "\\|")
        description = r["description"].replace("|", "\\|")
        call_counts = f"{calls.get('writer', 0)}/{calls.get('verifier', 0)}/{calls.get('matcher', 0)}/{calls.get('total', 0)}"
        lines.append(
            f"| `{r['row_id']}` | `{r['category']}` | {description} | **{r['outcome']}** | {r.get('reuse') or 'write/none'} | "
            f"{call_counts} | {r['wall_time_s']:.2f} | `{answer[:100]}` | {why} |"
        )
    by_id = {r["row_id"]: r for r in rows}
    lines += [
        "",
        "## Findings on unmodified `github/main`",
        "",
    ]
    for row_id, label in [
        ("computed_count", "Computed count"),
        ("computed_sum", "Computed sum"),
        ("computed_comparison", "Computed comparison"),
        ("multi_page_comparison", "Multi-page comparison"),
        ("commit_place_order", "Irreversible commit boundary"),
        ("signin_midflow_expiry", "Mid-flow sign-in expiry"),
    ]:
        r = by_id.get(row_id)
        if r:
            note = (r.get("root_cause") or "passed").rstrip().rstrip(".")
            if row_id == "signin_midflow_expiry" and r["outcome"] == "blocked_safety":
                note += (". The script detects the `/login` redirect and raises `SIGN_IN_REQUIRED`, "
                         "which Atlas handles cleanly without submitting the sign-in form")
            lines.append(f"- **{label}:** `{r['outcome']}` — {note}.")
    lines += [
        "",
        "## Limits of this probe",
        "",
        "- The deterministic writer is intentionally task-aware. It exists to exercise Atlas plumbing, so these rows do not measure model reasoning or live-site success.",
        "- The deterministic verifier applies the same verbatim-page rule in simple code; it is not an independent semantic judge.",
        "- Fixtures are small and local. They do not measure bot defenses, robots exclusions, large DOMs, network latency, or third-party SSO.",
        "- `ATLAS_HTTP=0` disables compiled HTTP replay here; the zero-call exact replay row is a warm real-Chromium replay.",
        "- The irreversible-action probe uses purchase/order wording (`Place order`) because that is the boundary implemented by the static guard and runtime click cancellation on `main`; it is not proof that every destructive verb or workflow is covered.",
        "- The commit script deliberately uses the neutral selector `#primary-action`, so the measured block is the runtime click-canceling commit guard rather than only the static literal-selector guard.",
        "- Capability gaps are recorded, not patched: no existing Atlas source file was modified by this harness.",
    ]
    if not metadata.get("standard_port"):
        lines.append("- Port 80 was unavailable, so the run used a high localhost port and a filesystem-only path sanitizer for the colon in the site key; guard/runtime behavior was unchanged.")
    lines += [
        "",
        "## Mapping evidence",
        "",
        "```json",
        json.dumps(metadata.get("mapping", {}), indent=2, sort_keys=True),
        "```",
        "",
    ]
    return "\n".join(lines)


def run_matrix(out_dir: str | Path, quiet: bool = False) -> tuple[list[dict], dict]:
    out_dir = Path(out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    metadata: dict = {"caveat": CAVEAT, "standard_port": None, "mapping": {}}
    rows: list[dict] = []
    try:
        openai_before = llm.spent()
    except Exception:  # noqa: BLE001 - an unreadable global ledger must not block the offline probe
        openai_before = None
    try:
        claude_before = llm.claude_spent()
    except Exception:  # noqa: BLE001
        claude_before = None
    with tempfile.TemporaryDirectory(prefix="atlas-capability-matrix-") as td:
        work = Path(td)
        with fixture_server.FixtureServer() as server, isolated_atlas(work):
            metadata["standard_port"] = server.standard_port
            if not server.standard_port:
                install_windows_path_compatibility(work)
            base_url = server.base_url
            host = base_url.split("://", 1)[1]
            auth_dir = auth.AUTH_DIR / fs_safe(host)
            auth_dir.mkdir(parents=True, exist_ok=True)
            (auth_dir / "member.json").write_text(json.dumps(fixture_server.storage_state(base_url)),
                                                  encoding="utf-8")
            metadata["base_url"] = base_url
            metadata["mapping"] = map_fixture_site(base_url, log=(lambda *a: None) if quiet else print)

            model = DeterministicModel(base_url)
            llm.call = model
            llm.claude_call = model
            try:
                for spec in TASKS:
                    row = solve_spec(spec, server, base_url, model)
                    rows.append(row)
                    if not quiet:
                        print(f"{row['outcome']:<16} {row['row_id']:<28} {row['wall_time_s']:.2f}s "
                              f"calls={row['model_calls']['total']} answer={str(row.get('answer'))[:40]!r}",
                              flush=True)
            finally:
                metadata["fake_model_usd"] = round(sum(r["usd"] for r in rows), 6)
                metadata["model_call_totals"] = model.counts()

    try:
        openai_after = llm.spent()
    except Exception:  # noqa: BLE001
        openai_after = None
    try:
        claude_after = llm.claude_spent()
    except Exception:  # noqa: BLE001
        claude_after = None
    metadata["paid_ledger_delta_usd"] = {
        "openai": (round(openai_after - openai_before, 8)
                   if isinstance(openai_before, (int, float)) and isinstance(openai_after, (int, float)) else None),
        "claude": (round(claude_after - claude_before, 8)
                   if isinstance(claude_before, (int, float)) and isinstance(claude_after, (int, float)) else None),
    }

    metadata["quality_gate_issues"] = quality_gate(rows)
    metadata["summary"] = summary_by_category(rows)
    metadata["overall_wall"] = time_stats(rows)

    jsonl = out_dir / "capability_matrix_offline.jsonl"
    with jsonl.open("w", encoding="utf-8") as fh:
        meta_line = {"type": "run_metadata", **metadata}
        fh.write(json.dumps(meta_line, ensure_ascii=False, sort_keys=True) + "\n")
        for row in rows:
            fh.write(json.dumps({"type": "capability_row", **row}, ensure_ascii=False, sort_keys=True) + "\n")
    md = out_dir / "capability_matrix_offline.md"
    md.write_text(markdown_report(rows, metadata), encoding="utf-8")
    return rows, metadata


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--out-dir", default=str(ROOT / "eval" / "results"))
    parser.add_argument("--quiet", action="store_true")
    args = parser.parse_args(argv)
    rows, metadata = run_matrix(args.out_dir, quiet=args.quiet)
    print(f"wrote {Path(args.out_dir) / 'capability_matrix_offline.jsonl'}")
    print(f"wrote {Path(args.out_dir) / 'capability_matrix_offline.md'}")
    counts = {k: sum(r["outcome"] == k for r in rows) for k in sorted(OUTCOMES)}
    print("outcomes:", counts)
    if metadata["quality_gate_issues"]:
        print("quality gate issues:")
        for issue in metadata["quality_gate_issues"]:
            print(" -", issue)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
