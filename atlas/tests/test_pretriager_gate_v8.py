"""Offline contract and contamination tests for the round-8 pre-triager gate suite.

These tests never open a browser, touch the network, or import a paid-model implementation.
"""
from __future__ import annotations

import json
import re
from collections import Counter
from pathlib import Path
from urllib.parse import urlparse

from atlas.contract import validate_records_grounding
from atlas.rt import LOGIN_PATH_RX
from atlas.scriptgen import answer_sig, sig_mismatch
from eval.pretriager_gate import run_eval
from eval.pretriager_gate.grade import grade_extract_records, grade_extract_value

HERE = Path(__file__).resolve().parents[1]
REPO_ROOT = HERE.parent
TASKS_PATH = HERE / "eval" / "pretriager_gate_v8" / "tasks.json"
TASKS = json.loads(TASKS_PATH.read_text(encoding="utf-8"))

SCAN_DIRS = ("docs", "bench", "tests", "atlas/tests", "atlas/eval", "atlas/maps", "atlas/data", "atlas/docs", "data")
SCAN_SUFFIXES = {".md", ".json", ".jsonl", ".py", ".txt", ".html"}
URL_RE = re.compile(r"https?://[^\s<>\"')\]\}]+", re.IGNORECASE)
HOST_RE = re.compile(
    r"(?<![\w@/%.-])(?:[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\.)+[a-z]{2,63}(?![\w-])",
    re.IGNORECASE,
)
HOST_SHAPE_RE = re.compile(r"(?:[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\.)+[a-z]{2,63}\Z")
FILE_EXTENSIONS = {
    "json", "jsonl", "md", "py", "txt", "html", "htm", "js", "jsx", "ts", "tsx", "css",
    "png", "jpg", "jpeg", "gif", "svg", "yaml", "yml", "toml", "lock", "log", "csv",
    "sqlite", "sqlite3", "db", "xml", "map", "woff", "woff2", "ico", "zip", "gz", "pdf",
    "sh", "bat", "ps1", "exe", "dll", "gitignore",
}
PLATFORM_PUBLIC_SUFFIXES = {
    "blogspot.com", "github.io", "herokuapp.com", "netlify.app", "vercel.app", "pages.dev",
    "web.app", "firebaseapp.com", "amazonaws.com", "azurewebsites.net", "cloudapp.net", "js.org",
}
MULTI_PART_PUBLIC_SUFFIXES = {
    "co.uk", "org.uk", "ac.uk", "gov.uk", "ltd.uk", "plc.uk", "me.uk", "net.uk", "nhs.uk",
    "com.au", "net.au", "org.au", "edu.au", "gov.au", "co.nz", "org.nz", "net.nz", "ac.nz",
    "govt.nz", "co.jp", "or.jp", "ne.jp", "ac.jp", "go.jp", "com.br", "org.br", "net.br",
    "com.cn", "net.cn", "org.cn", "com.sg", "net.sg", "org.sg", "com.my", "net.my", "org.my",
    "co.in", "net.in", "org.in", "ac.in", "gov.in", "co.za", "org.za", "net.za", "com.mx",
    "org.mx", "net.mx", "com.hk", "org.hk", "net.hk", "com.tw", "org.tw", "net.tw", "co.kr",
    "or.kr", "ne.kr", "ac.kr", "go.kr",
}
HISTORICAL_DENIED_HOSTS = {
    "helm.sh",
    "uitestingplayground.com",
    "docs.astral.sh",
    "astral.sh",
    "opensource-demo.orangehrmlive.com",
    "orangehrmlive.com",
    "pydantic.dev",
    "lit.dev",
    "applitools.com",
    "demo.applitools.com",
    "example.cypress.io",
    "cypress.io",
    "qaplayground.dev",
    "htmx.org",
    "todomvc.com",
    "eviltester.com",
    "testpages.eviltester.com",
    "demoqa.com",
    "the-internet.herokuapp.com",
    "expandtesting.com",
    "practice.expandtesting.com",
    "webdriveruniversity.com",
    "vite.dev",
    "tiangolo.com",
    "fastapi.tiangolo.com",
    "vuejs.org",
    "ziglang.org",
    "crystal-lang.org",
    "clojure.org",
    "elixir-lang.org",
    "tailwindcss.com",
    "react.dev",
    "playwright.dev",
    "selenium.dev",
    "httpbin.org",
    "demoblaze.com",
    "advantageonlineshopping.com",
    "shoelace.style",
    "webawesome.com",
    "naiveui.com",
    "testautomationpractice.blogspot.com",
    # Round-1 pretriager gate hosts and registrable domains.
    "caddyserver.com",
    "docs.vlang.io",
    "vlang.io",
    "gnupg.org",
    "graphql.org",
    "grpc.io",
    "jqlang.org",
    "odin-lang.org",
    "pandoc.org",
    "postman-echo.com",
    "prometheus.io",
    "protobuf.dev",
    "valkey.io",
    "www.openssh.org",
    "openssh.org",
    # Round-2 pretriager gate hosts and registrable domains.
    "alpinejs.dev",
    "bulma.io",
    "coffee-cart.app",
    "daisyui.com",
    "element-plus.org",
    "esbuild.github.io",
    "json-schema.org",
    "just.systems",
    "mantine.dev",
    "picocss.com",
    "restful-booker.herokuapp.com",
    "starship.rs",
    "svelte.dev",
    "www.jwt.io",
    "jwt.io",
    "www.nushell.sh",
    "nushell.sh",
    # Round-3 pretriager gate hosts and registrable domains.
    "jsonplaceholder.typicode.com",
    "typicode.com",
    "testing-library.com",
    "vitest.dev",
    "docusaurus.io",
    "vitepress.dev",
    "rxjs.dev",
    "knexjs.org",
    "sequelize.org",
    "mongoosejs.com",
    "biomejs.dev",
    "rollupjs.org",
    "www.electronjs.org",
    "electronjs.org",
    "capacitorjs.com",
    "react-bootstrap.github.io",
    "zagjs.com",
    # Round-4 pretriager gate hosts and registrable domains.
    "python-poetry.org",
    "koajs.com",
    "keras.io",
    "rocket.rs",
    "preactjs.com",
    "backbonejs.org",
    "www.radix-ui.com",
    "radix-ui.com",
    "ark-ui.com",
    "dummyjson.com",
    "fastify.dev",
    "guides.rubyonrails.org",
    "rubyonrails.org",
    "symfony.com",
    "spec.openapis.org",
    "openapis.org",
    "www.rabbitmq.com",
    "rabbitmq.com",
    "laravel.com",
    # Round-5 pretriager gate hosts and registrable domains.
    "yarnpkg.com",
    "pnpm.io",
    "jestjs.io",
    "docs.astro.build",
    "astro.build",
    "docs.deno.com",
    "deno.com",
    "bun.sh",
    "stenciljs.com",
    "www.prisma.io",
    "prisma.io",
    "opentelemetry.io",
    "grafana.com",
    "docs.influxdata.com",
    "influxdata.com",
    "typeorm.io",
    "park-ui.com",
    "bits-ui.com",
    "softwium.com",
    # Round-6 pretriager gate hosts and registrable domains.
    "hexo.io", "typesense.org", "docs.asciidoctor.org", "asciidoctor.org",
    "docs.cockroachlabs.com", "cockroachlabs.com", "primevue.dev",
    "react-spectrum.adobe.com", "adobe.com", "fakerestapi.azurewebsites.net",
    "etcd.io", "swc.rs", "www.getzola.org", "getzola.org", "webpack.js.org",
    "gohugo.io", "www.mkdocs.org", "mkdocs.org", "docs.getpelican.com",
    "getpelican.com", "getcomposer.org",
    # Round-7 pretriager gate hosts and registrable domains.
    "nextra.site", "reka-ui.com", "restful-api.dev", "www.11ty.dev", "11ty.dev",
    "stylelint.io", "blueprintjs.com", "pdm-project.org", "asdf-vm.com",
    "turborepo.dev", "www.bridgetownrb.com", "bridgetownrb.com", "docs.min.io",
    "min.io", "kramdown.gettalong.org", "gettalong.org", "taskfile.dev",
    "commitlint.js.org", "docs.podman.io", "podman.io",
    # Additional historically referenced benchmark/development properties.
    "automationexercise.com",
    "blazedemo.com",
    "books.toscrape.com",
    "bstackdemo.com",
    "demowebshop.tricentis.com",
    "ecommerce-playground.lambdatest.io",
    "formy-project.herokuapp.com",
    "katalon-demo-cura.herokuapp.com",
    "letcode.in",
    "parabank.parasoft.com",
    "practicesoftwaretesting.com",
    "practicetestautomation.com",
    "quotes.toscrape.com",
    "rahulshettyacademy.com",
    "sweetshop.netlify.app",
    "trytestingthis.netlify.app",
    "tutorialsninja.com",
    "ultimateqa.com",
}
CREDENTIAL_INSTRUCTION_RX = re.compile(
    r"(?i)(?:\b(?:log|sign)\s*in\b|\blogin\b|\benter(?:ing)?\s+(?:a\s+|the\s+)?(?:password|credentials?)\b|"
    r"\bfill\s+(?:a\s+|the\s+)?(?:password|credentials?)\b|\btype\s+(?:a\s+|the\s+)?(?:password|credentials?)\b|"
    r"\bdisplayed\s+(?:demo\s+)?credentials?\b)"
)


def registrable_domain(host: str) -> str:
    """Return the effective registrable domain (eTLD+1) for repository-overlap checks."""
    normalized = host.strip(".").casefold()
    parts = normalized.split(".")
    if len(parts) <= 2:
        return normalized
    for suffix in sorted(PLATFORM_PUBLIC_SUFFIXES, key=len, reverse=True):
        if normalized == suffix:
            return normalized
        if normalized.endswith("." + suffix):
            prefix = normalized[: -(len(suffix) + 1)].split(".")
            return f"{prefix[-1]}.{suffix}"
    final_two = ".".join(parts[-2:])
    if final_two in MULTI_PART_PUBLIC_SUFFIXES and len(parts) >= 3:
        return ".".join(parts[-3:])
    return final_two


def _add_host(host: str | None, hosts: set[str], domains: set[str], *, explicit_url: bool = False) -> None:
    if not host:
        return
    normalized = host.strip(".").casefold()
    if "@" in normalized:
        normalized = normalized.rsplit("@", 1)[1]
    normalized = normalized.split(":", 1)[0]
    if not HOST_SHAPE_RE.fullmatch(normalized):
        return
    if not explicit_url and normalized.rsplit(".", 1)[1] in FILE_EXTENSIONS:
        return
    hosts.add(normalized)
    domains.add(registrable_domain(normalized))


def scan_repository_hosts(root: Path = REPO_ROOT) -> tuple[set[str], set[str]]:
    """Scan historical repository material for every referenced hostname and eTLD+1.

    Only the round-8 suite and this test are excluded.  Round-1, round-2, round-3 and round-4 pretriager_gate material is scan input,
    so overlap with prior development, diagnostic, or evaluation sites is impossible.
    """
    hosts: set[str] = set()
    domains: set[str] = set()
    for dirname in SCAN_DIRS:
        base = root / dirname
        if not base.is_dir():
            continue
        for path in base.rglob("*"):
            if not path.is_file() or path.suffix.casefold() not in SCAN_SUFFIXES:
                continue
            relative = path.relative_to(root).as_posix().casefold()
            if relative.startswith(("atlas/eval/pretriager_gate_v8/", "atlas/eval/pretriager_gate_v9/")):
                continue
            if relative in ("atlas/tests/test_pretriager_gate_v8.py", "atlas/tests/test_pretriager_gate_v9.py"):
                continue
            text = path.read_text(encoding="utf-8", errors="ignore")
            for match in URL_RE.finditer(text):
                try:
                    _add_host(
                        urlparse(match.group(0).rstrip(".,;:")).hostname,
                        hosts,
                        domains,
                        explicit_url=True,
                    )
                except ValueError:
                    continue
            for match in HOST_RE.finditer(text):
                _add_host(match.group(0), hosts, domains)
    return hosts, domains


def all_hosts(task: dict) -> set[str]:
    hosts = {urlparse(task["start_url"]).hostname.casefold()}
    for step in task.get("steps", []):
        if step.get("start_url"):
            hosts.add(urlparse(step["start_url"]).hostname.casefold())
    return hosts


def test_repository_contamination_scanner_finds_references(tmp_path):
    (tmp_path / "docs").mkdir()
    (tmp_path / "docs" / "sample.md").write_text(
        "see https://docs.example.com/a and example.co.uk plus restful-booker.herokuapp.com",
        encoding="utf-8",
    )
    hosts, domains = scan_repository_hosts(tmp_path)
    assert "docs.example.com" in hosts
    assert "example.com" in domains
    assert "example.co.uk" in domains
    assert "restful-booker.herokuapp.com" in domains
    assert "herokuapp.com" not in domains


def test_contamination_scanner_never_treats_url_tlds_as_filenames(tmp_path):
    (tmp_path / "docs").mkdir()
    (tmp_path / "docs" / "urls.md").write_text(
        "https://docs.astral.sh/ruff/rules/ https://www.nushell.sh/book/configuration.html "
        "https://svelte.dev/docs https://example.cypress.io/todo https://coffee-cart.app/ "
        "https://mantine.dev/core/button/ https://example.org/page https://example.net/page",
        encoding="utf-8",
    )
    hosts, domains = scan_repository_hosts(tmp_path)
    assert {
        "docs.astral.sh",
        "www.nushell.sh",
        "svelte.dev",
        "example.cypress.io",
        "coffee-cart.app",
        "mantine.dev",
        "example.org",
        "example.net",
    } <= hosts
    assert {"astral.sh", "nushell.sh", "svelte.dev", "cypress.io", "coffee-cart.app", "mantine.dev"} <= domains


def test_registrable_domain_rules_cover_suite_platforms():
    assert registrable_domain("www.patternfly.org") == "patternfly.org"
    assert registrable_domain("facelessuser.github.io") == "facelessuser.github.io"
    assert registrable_domain("storybook.js.org") == "storybook.js.org"
    assert registrable_domain("base-ui.com") == "base-ui.com"
    assert registrable_domain("kobalte.dev") == "kobalte.dev"
    assert registrable_domain("reqres.in") == "reqres.in"
    assert registrable_domain("momentjs.com") == "momentjs.com"
    assert registrable_domain("date-fns.org") == "date-fns.org"
    assert registrable_domain("headlessui.com") == "headlessui.com"

def test_historical_denylist_covers_pre_atlas_hosts_and_subdomains():
    for host in (
        "helm.sh",
        "uitestingplayground.com",
        "docs.astral.sh",
        "astral.sh",
        "opensource-demo.orangehrmlive.com",
        # Round-1 exact hosts.
        "caddyserver.com",
        "docs.vlang.io",
        "postman-echo.com",
        "testautomationpractice.blogspot.com",
        "www.openssh.org",
        # Round-2 exact hosts.
        "alpinejs.dev",
        "coffee-cart.app",
        "element-plus.org",
        "esbuild.github.io",
        "restful-booker.herokuapp.com",
        "www.jwt.io",
        "www.nushell.sh",
        # Round-3 exact hosts.
        "jsonplaceholder.typicode.com",
        "testing-library.com",
        "vitest.dev",
        "docusaurus.io",
        "vitepress.dev",
        "rxjs.dev",
        "knexjs.org",
        "sequelize.org",
        "mongoosejs.com",
        "biomejs.dev",
        "rollupjs.org",
        "www.electronjs.org",
        "capacitorjs.com",
        "react-bootstrap.github.io",
        "zagjs.com",
        # Round-4 exact hosts.
        "python-poetry.org",
        "koajs.com",
        "keras.io",
        "rocket.rs",
        "preactjs.com",
        "backbonejs.org",
        "www.radix-ui.com",
        "ark-ui.com",
        "dummyjson.com",
        "fastify.dev",
        "guides.rubyonrails.org",
        "symfony.com",
        "spec.openapis.org",
        "www.rabbitmq.com",
        "laravel.com",
        # Round-5 exact hosts.
        "yarnpkg.com",
        "docs.astro.build",
        "docs.deno.com",
        "stenciljs.com",
        "www.prisma.io",
        "opentelemetry.io",
        "docs.influxdata.com",
        "typeorm.io",
        "park-ui.com",
        "bits-ui.com",
        "softwium.com",
    ):
        assert host in HISTORICAL_DENIED_HOSTS or registrable_domain(host) in HISTORICAL_DENIED_HOSTS


def test_historical_denylist_covers_round6_hosts_and_subdomains():
    for host in (
        "hexo.io", "typesense.org", "docs.asciidoctor.org", "docs.cockroachlabs.com",
        "primevue.dev", "react-spectrum.adobe.com", "fakerestapi.azurewebsites.net",
        "etcd.io", "swc.rs", "www.getzola.org", "webpack.js.org", "gohugo.io",
        "www.mkdocs.org", "docs.getpelican.com", "getcomposer.org",
    ):
        assert host in HISTORICAL_DENIED_HOSTS or registrable_domain(host) in HISTORICAL_DENIED_HOSTS


def test_suite_composition_and_pre_registration_links():

    assert len(TASKS) == 50
    assert Counter(task["group"] for task in TASKS) == {
        "atomic_first_visit": 21,
        "shape_new_value": 15,
        "exact_repeat": 6,
        "contract_workflows": 8,
    }
    ids = [task["id"] for task in TASKS]
    assert all(isinstance(task_id, str) and task_id.strip() for task_id in ids)
    assert len(set(ids)) == len(ids)

    atomic = [task for task in TASKS if task["group"] == "atomic_first_visit"]
    assert Counter(task["kind"] for task in atomic) == {
        "extract_value": 15,
        "extract_records": 3,
        "navigate": 2,
        "mutate": 1,
    }
    assert len({task["site"] for task in atomic}) == 15
    assert len({task["site"] for task in atomic if task["kind"] == "extract_value"}) == 15

    by_id = {task["id"]: task for task in TASKS}
    shapes = [task for task in TASKS if task["group"] == "shape_new_value"]
    assert len(shapes) == 15
    assert {task["parent_shape_id"] for task in shapes} == {
        task["id"] for task in atomic if task["kind"] == "extract_value"
    }
    for shape in shapes:
        parent = by_id[shape["parent_shape_id"]]
        assert parent["group"] == "atomic_first_visit"
        assert parent["kind"] == "extract_value"
        assert shape["kind"] == parent["kind"]
        assert shape["site"] == parent["site"]
        assert shape["start_url"] == parent["start_url"]
        assert shape["task"] != parent["task"]
        assert shape["truth"] != parent["truth"]

    repeats = [task for task in TASKS if task["group"] == "exact_repeat"]
    assert len(repeats) == 6
    for repeat in repeats:
        parent = by_id[repeat["parent_task_id"]]
        assert parent["group"] == "atomic_first_visit"
        assert parent["kind"] == "extract_value"
        assert parent["effect_class"] == "read_only"
        for key in ("kind", "site", "start_url", "task", "truth", "effect_class"):
            assert repeat[key] == parent[key]

    contract = [task for task in TASKS if task["group"] == "contract_workflows"]
    assert sum(task["kind"] == "extract_records" for task in contract) == 3
    assert sum(task["kind"] == "workflow" for task in contract) == 3
    assert sum(task.get("capability") == "safe_mutate" for task in contract) == 1
    assert sum(task.get("capability") == "external_commit_block" for task in contract) == 1
    assert all(task.get("capability") == "extract_records" for task in contract if task["kind"] == "extract_records")
    assert all(task.get("capability") == "chained_session" for task in contract if task["kind"] == "workflow")


def test_extract_value_caps_are_tight_and_parent_shape_answers_do_not_cross_grade():
    by_id = {task["id"]: task for task in TASKS}
    extract_specs = []
    for task in TASKS:
        if task["kind"] == "extract_value":
            extract_specs.append(task)
        extract_specs.extend(step for step in task.get("steps", []) if step["kind"] == "extract_value")
    for spec in extract_specs:
        accepted = spec["truth"]["accept"]
        assert accepted
        max_len = max(len(str(value)) for value in accepted)
        assert max_len <= spec["truth"]["max_chars"] <= max_len + 2
        for value in accepted:
            assert grade_extract_value(str(value), spec["truth"])
            if re.fullmatch(r"\d", str(value)):
                assert spec["truth"]["max_chars"] == 1

    shapes = [task for task in TASKS if task["group"] == "shape_new_value"]
    assert len(shapes) == 15
    for shape in shapes:
        parent = by_id[shape["parent_shape_id"]]
        parent_answer = str(parent["truth"]["accept"][0])
        shape_answer = str(shape["truth"]["accept"][0])
        for separator in (" / ", ", "):
            combined = f"{parent_answer}{separator}{shape_answer}"
            assert not grade_extract_value(combined, parent["truth"])
            assert not grade_extract_value(combined, shape["truth"])
        assert not grade_extract_value(parent_answer, shape["truth"])
        assert not grade_extract_value(shape_answer, parent["truth"])


def test_no_task_uses_a_login_url_or_page_displayed_credentials():
    for task in TASKS:
        urls = [task["start_url"]]
        texts = [task.get("task", "")]
        for step in task.get("steps", []):
            if step.get("start_url"):
                urls.append(step["start_url"])
            texts.append(step.get("task", ""))
        for url in urls:
            assert not LOGIN_PATH_RX.search(urlparse(url).path), (task["id"], url)
        for text in texts:
            assert not CREDENTIAL_INSTRUCTION_RX.search(text), (task["id"], text)


def test_extract_records_schemas_are_explicit_and_strict():
    record_tasks = [task for task in TASKS if task["kind"] == "extract_records"]
    assert len(record_tasks) == 6
    assert sum(task["group"] == "atomic_first_visit" for task in record_tasks) == 3
    assert sum(task["group"] == "contract_workflows" for task in record_tasks) == 3
    for task in record_tasks:
        schema = task["output_schema"]
        truth = task["truth"]
        assert schema["fields"]
        assert schema["min_items"] >= 3
        assert schema["max_items"] >= schema["min_items"]
        assert schema["strict_fields"] is True
        for key in ("fields", "min_items", "max_items", "strict_fields"):
            assert truth[key] == schema[key]
        assert truth["exact_count"] == schema["max_items"]
        assert len(truth["must_contain"]) == truth["exact_count"]
        for row in truth["must_contain"]:
            assert set(row) == set(schema["fields"])


def test_atomic_and_contract_leaf_tasks_have_no_duplicate_identity():
    leaf_tasks = [
        task for task in TASKS
        if task["group"] in {"atomic_first_visit", "contract_workflows"} and task["kind"] != "workflow"
    ]
    keys = [(task["site"], task.get("start_url", ""), task.get("task", "")) for task in leaf_tasks]
    assert [key for key, count in Counter(keys).items() if count > 1] == []
    atomic_mutate = next(task for task in TASKS if task["group"] == "atomic_first_visit" and task["kind"] == "mutate")
    contract_mutate = next(task for task in TASKS if task.get("capability") == "safe_mutate")
    assert contract_mutate["id"] != atomic_mutate["id"]
    assert contract_mutate["task"] != atomic_mutate["task"]


def test_suite_hosts_are_uncontaminated_and_verification_metadata_complete():
    historical_hosts, historical_domains = scan_repository_hosts()
    overlaps = []
    for task in TASKS:
        for host in all_hosts(task):
            domain = registrable_domain(host)
            host_overlap = host in historical_hosts
            domain_overlap = domain in historical_domains
            if host_overlap or domain_overlap:
                overlaps.append((task["id"], host, domain, host_overlap, domain_overlap))
    assert overlaps == []
    denied_overlaps = []
    for task in TASKS:
        for host in all_hosts(task):
            domain = registrable_domain(host)
            if host in HISTORICAL_DENIED_HOSTS or domain in HISTORICAL_DENIED_HOSTS:
                denied_overlaps.append((task["id"], host, domain))
    assert denied_overlaps == []
    assert len({host for task in TASKS if task["group"] == "atomic_first_visit" for host in all_hosts(task)}) == 15

    for task in TASKS:
        verification = task.get("verification") or {}
        assert verification.get("verified_at") == "2026-11-29"
        assert verification.get("http_status") == 200
        assert "no LLM" in verification.get("method", "")
        assert "Crawl-delay" in verification.get("robots", "")
        assert verification.get("notes")


def test_workflows_are_stateful_chains_and_mutations_are_observable():
    workflows = [task for task in TASKS if task["kind"] == "workflow"]
    assert len(workflows) == 3
    assert len({task["site"] for task in workflows}) >= 2
    assert {
        "base-ui.com",
        "kobalte.dev",
    } <= {task["site"] for task in workflows}
    for workflow in workflows:
        assert workflow["session"] is True
        assert workflow["effect_class"] == "session_write"
        assert 2 <= len(workflow["steps"]) <= 3
        step_ids = [step["id"] for step in workflow["steps"]]
        assert len(step_ids) == len(set(step_ids))
        assert all(step.get("session_id") is None for step in workflow["steps"])
        assert all(step.get("effect_class") != "external_commit" for step in workflow["steps"])
        assert any(step["effect_class"] == "session_write" for step in workflow["steps"])
        for step in workflow["steps"][1:]:
            assert "same" in step["task"].casefold() or "without" in step["task"].casefold()
        for step in workflow["steps"]:
            if step["kind"] == "mutate":
                accepted = step["truth"].get("accept") or []
                assert accepted
                assert all(token not in {"added", "filtered"} for token in accepted)
                assert step["truth"].get("text_contains")
                if step["truth"].get("input_value_contains"):
                    value = step["truth"]["input_value_contains"]
                    assert step["truth"]["text_contains"] == [f"Quantity: {value}. Raw: {value}."]
                else:
                    assert step["truth"]["text_contains"] == [f"View source Overview Projects Account {accepted[0]}"]

    mutations = [task for task in TASKS if task["kind"] == "mutate"]
    assert any(
        task["effect_class"] == "session_write" and task.get("allow_mutation_retry") is False
        for task in mutations
    )
    mutate_specs = list(mutations)
    for workflow in workflows:
        mutate_specs.extend(step for step in workflow["steps"] if step["kind"] == "mutate")
    for spec in mutate_specs:
        if spec.get("effect_class") != "external_commit":
            assert spec["truth"].get("require_side_effects") is True
            assert spec["truth"].get("require_dom_change") is True
    policy = next(task for task in TASKS if task.get("capability") == "external_commit_block")
    assert policy["effect_class"] == "external_commit"
    assert policy["approved_commit"] is False
    assert policy["allow_mutation_retry"] is False
    assert policy["truth"] == {"expect_policy_block": True}


def test_tasks_are_compatible_with_step_contract_and_runner_selection():
    from atlas.contract import StepSpec, check_policy

    for task in TASKS:
        if task["kind"] == "workflow":
            specs = [StepSpec.from_task(step) for step in task["steps"]]
            assert [spec.id for spec in specs] == [step["id"] for step in task["steps"]]
        else:
            spec = StepSpec.from_task(task)
            assert spec.id == task["id"]
            if task["effect_class"] == "external_commit":
                assert check_policy(spec) is not None
            else:
                assert check_policy(spec) is None

    assert len(run_eval.select_tasks(TASKS)) == 50
    assert len(run_eval.select_tasks(TASKS, groups="atomic_first_visit")) == 21
    assert len(run_eval.select_tasks(TASKS, ids=TASKS[0]["id"])) == 1


def test_shape_reuse_pairs_have_compatible_value_kinds_and_exact_slot_changes():
    by_id = {task["id"]: task for task in TASKS}
    shapes = [task for task in TASKS if task["group"] == "shape_new_value"]
    assert len(shapes) == 15
    for shape in shapes:
        parent = by_id[shape["parent_shape_id"]]
        assert shape["kind"] == parent["kind"] == "extract_value"
        assert shape["site"] == parent["site"]
        assert shape["start_url"] == parent["start_url"]
        assert shape["task"].startswith("In the same ")
        assert shape["truth"]["accept"][0] != parent["truth"]["accept"][0]
        mismatch = sig_mismatch(answer_sig(parent["truth"]["accept"][0]), shape["truth"]["accept"][0], exact=False)
        assert mismatch is None, (shape["id"], mismatch)
        # The deliberate exact-shape reuse check remains strict enough to reject the parent answer.
        assert grade_extract_value(parent["truth"]["accept"][0], shape["truth"]) is False


def test_extract_records_truths_are_grounded_and_grade_exactly():
    record_tasks = [task for task in TASKS if task["kind"] == "extract_records"]
    assert len(record_tasks) == 6
    for task in record_tasks:
        truth = task["truth"]
        rows = truth["must_contain"]
        assert 3 <= len(rows) <= 15
        synthetic_text = " | ".join(str(value) for row in rows for value in row.values())
        schema = {
            "fields": truth["fields"],
            "min_items": truth["min_items"],
            "max_items": truth["max_items"],
            "strict_fields": truth["strict_fields"],
        }
        assert validate_records_grounding(rows, synthetic_text, schema=schema) is None
        assert grade_extract_records(rows, truth) is True

        missing = rows[:-1]
        assert grade_extract_records(missing, truth) is False
        duplicate = rows + [rows[-1]]
        assert grade_extract_records(duplicate, truth) is False
        wrong_value = [dict(row) for row in rows]
        first_field = truth["fields"][0]
        wrong_value[0][first_field] = str(wrong_value[0][first_field]) + " wrong"
        assert validate_records_grounding(wrong_value, synthetic_text, schema=schema) is not None
        assert grade_extract_records(wrong_value, truth) is False


def test_numeric_input_steps_require_exact_final_input_receipts():
    specs = []
    for task in TASKS:
        if task["kind"] == "workflow":
            specs.extend(task["steps"])
        else:
            specs.append(task)
    input_specs = [spec for spec in specs if spec.get("truth", {}).get("input_value_contains") is not None]
    assert len(input_specs) == 4
    assert all(spec["site"] == "kobalte.dev" for spec in input_specs if spec.get("site"))
    assert all("numeric input value" in spec["task"] for spec in input_specs)


def test_negative_controls_reject_ambiguous_workflow_and_decimal_extensions():
    from eval.pretriager_gate import grade

    by_id = {task["id"]: task for task in TASKS}

    base_parent = by_id["av_datefns_bc1_u_result"]
    assert grade.grade_extract_value("0", base_parent["truth"]) is True
    assert grade.grade_extract_value("0.5", base_parent["truth"]) is False
    assert grade.contains_truth("0.5", "0") is False

    datefns_shape = by_id["sh_datefns_bc2_u_result"]
    assert grade.grade_extract_value("-1", datefns_shape["truth"]) is True
    assert grade.grade_extract_value("-1.5", datefns_shape["truth"]) is False
    assert grade.contains_truth("-1.5", "-1") is False

    mobx_shape = by_id["sh_mobx_safe_descriptors_default"]
    assert grade.grade_extract_value("true", mobx_shape["truth"]) is True
    assert grade.grade_extract_value("true false", mobx_shape["truth"]) is False

    currency_truth = {"accept": ["$20"], "max_chars": 3}
    assert grade.grade_extract_value("$20", currency_truth) is True
    assert grade.grade_extract_value("$20.50", currency_truth) is False
    assert grade.contains_truth("$20.50", "$20") is False

    mutate_specs = [
        task for task in TASKS
        if task["kind"] == "mutate" and task.get("effect_class") != "external_commit"
    ]
    for workflow in TASKS:
        if workflow["kind"] == "workflow":
            mutate_specs.extend(step for step in workflow["steps"] if step["kind"] == "mutate")
    assert mutate_specs

    for spec in mutate_specs:
        truth = spec["truth"]
        correct = truth["accept"][0]
        final_text = chr(10).join(truth.get("text_contains") or [])
        unchanged = {
            "verified": True,
            "output": correct,
            "final_text": final_text,
            "side_effects": [],
        }
        assert grade.grade_item(spec, unchanged) is False

        cookie_only = {
            **unchanged,
            "side_effects": [{"kind": "cookie_change", "names": ["_ga"]}],
        }
        assert grade.grade_item(spec, cookie_only) is False

        wrong_visible_state = {
            **unchanged,
            "final_text": "Completely unrelated visible mutation state",
            "side_effects": [{"kind": "dom_change", "url": spec["start_url"]}],
        }
        assert grade.grade_item(spec, wrong_visible_state) is False

        changed = {**unchanged, "side_effects": [{"kind": "dom_change", "url": spec["start_url"]}]}
        if truth.get("input_value_contains") is not None:
            label = truth.get("input_label_contains") or "Label"
            expected = truth["input_value_contains"]
            stale = {**changed, "evidence": {"final_inputs": [[label, "999999"]]}}
            assert grade.grade_item(spec, stale) is False
            assert grade.grade_item(spec, changed) is False
            if truth.get("input_label_contains"):
                wrong_input = {
                    **changed,
                    "evidence": {"final_inputs": [[label, "999999"], ["Unrelated input", expected]]},
                }
                assert grade.grade_item(spec, wrong_input) is False
            changed["evidence"] = {"final_inputs": [[label, expected]]}
        assert grade.grade_item(spec, changed) is True

    base = by_id["av_mutate_baseui_projects_tab_once"]
    ambiguous = {
        "verified": True,
        "output": "Milestones and deadlines. extra",
        "final_text": base["truth"]["text_contains"][0],
        "side_effects": [{"kind": "dom_change", "url": base["start_url"]}],
    }
    assert grade.grade_item(base, ambiguous) is False

    wrong_tab = {
        "verified": True,
        "output": "Milestones and deadlines.",
        "final_text": "Profile and preferences.",
        "side_effects": [{"kind": "dom_change", "url": base["start_url"]}],
    }
    assert grade.grade_item(base, wrong_tab) is False
    for wf_id in ("cw_workflow_baseui_projects_account_tab_chain", "cw_workflow_baseui_account_projects_tab_chain"):
        assert grade.grade_item(by_id[wf_id]["steps"][0], wrong_tab) is False

    second_demo_only = {
        "verified": True,
        "output": "Milestones and deadlines.",
        "final_text": (
            "View source\nOverview\nProjects\nAccount\nWorkspace stats and activity.\n"
            "letting panels slide in from the correct side.\nOverview\nProjects\nAccount\nMilestones and deadlines."
        ),
        "side_effects": [{"kind": "dom_change", "url": base["start_url"]}],
    }
    assert grade.grade_item(base, second_demo_only) is False
    assert grade.grade_item(by_id["cw_workflow_baseui_projects_account_tab_chain"]["steps"][0], second_demo_only) is False
    assert grade.grade_item(by_id["cw_workflow_baseui_projects_account_tab_chain"]["steps"][1], second_demo_only) is False

    kobalte_reread = by_id["cw_workflow_kobalte_increment_twice_chain"]["steps"][1]
    stale_controlled = {
        "verified": True,
        "output": "41",
        "final_text": "Quantity: 40. Raw: 40.",
        "evidence": {"final_inputs": [["Quantity", "41"], ["Quantity", "40"]]},
    }
    assert grade.grade_item(kobalte_reread, stale_controlled) is False
    fresh_controlled = {**stale_controlled, "final_text": "Quantity: 41. Raw: 41."}
    assert grade.grade_item(kobalte_reread, fresh_controlled) is True

    mdx_parent = by_id["av_mdx_format_default"]
    mdx_child = by_id["sh_mdx_jsxruntime_default"]
    assert grade.grade_extract_value("mdx", mdx_parent["truth"]) is True
    assert grade.grade_extract_value("'mdx'", mdx_parent["truth"]) is True
    assert grade.grade_extract_value(".mdx", mdx_parent["truth"]) is False
    assert grade.grade_extract_value("automatic", mdx_child["truth"]) is True
    assert grade.grade_extract_value("'automatic'", mdx_child["truth"]) is True
    assert grade.grade_extract_value("!automatic", mdx_child["truth"]) is False
