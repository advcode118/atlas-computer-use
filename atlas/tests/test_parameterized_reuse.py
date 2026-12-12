"""End-to-end checks for deterministic reuse of parameterised shapes.

A local HTTP catalogue is browsed by the real script runner. The model is fake and counts every call:
the positive paths may verify the run (the verifier is mandatory) but must not pay a matcher or writer call.
"""
import ast
import http.server
import json
import re
import threading
from urllib.parse import parse_qs, unquote, urlsplit

import pytest

from atlas import drift, scriptgen as sg
from atlas import store
from atlas.tasktext import same_static_cues


BOOKS = [
    {"title": "Sharp Objects", "category": "Mystery", "price": "£18.20", "author": "Gillian Flynn"},
    {"title": "Dark Places", "category": "Mystery", "price": "£25.50", "author": "Gillian Flynn"},
    {"title": "The Silk Road", "category": "Science", "price": "£45.00", "author": "Peter Frankopan"},
    {"title": "The Ages of Gaia", "category": "Science", "price": "£19.95", "author": "James Lovelock"},
]


def slug(text: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", text.lower()).strip("-")


def pounds(price: str) -> float:
    return float(re.sub(r"[^0-9.]", "", price))


def book_by_title(title: str, category: str | None = None) -> dict | None:
    return next((b for b in BOOKS if b["title"].casefold() == title.casefold()
                 and (category is None or b["category"].casefold() == category.casefold())), None)


def first_under(category: str, maximum: str) -> str:
    limit = float(re.sub(r"[^0-9.]", "", maximum))
    hit = next((b for b in BOOKS if b["category"].casefold() == category.casefold() and pounds(b["price"]) <= limit), None)
    return hit["title"] if hit else "No matching books"


def product_html(book: dict) -> str:
    return f"""<!doctype html><html><head><title>{book['title']}</title></head><body><main>
<h1>{book['title']}</h1>
<p class="price">{book['price']}</p>
<p class="category">Category: {book['category']}</p>
<p class="author">Author: {book['author']}</p>
</main></body></html>"""


def category_html(category: str, maximum: str) -> str:
    answer = first_under(category, maximum)
    rows = "".join(f"<li>{b['title']} — {b['price']}</li>" for b in BOOKS
                   if b["category"].casefold() == category.casefold())
    return f"""<!doctype html><html><head><title>{category} books</title></head><body><main>
<h1>{category} books</h1>
<p class="result-title">{answer}</p>
<p>First match: {answer}</p>
<p>Category: {category}</p>
<p>Max price: {maximum}</p>
<ul>{rows}</ul>
</main></body></html>"""


class CatalogueHandler(http.server.BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def _html(self, body: str, status: int = 200):
        data = body.encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self):
        parts = [unquote(x) for x in urlsplit(self.path).path.split("/") if x]
        query = parse_qs(urlsplit(self.path).query)
        if len(parts) == 3 and parts[0] == "product" and parts[2].endswith(".html"):
            category, title_slug = parts[1], parts[2][:-5]
            book = next((b for b in BOOKS if slug(b["category"]) == category and slug(b["title"]) == title_slug), None)
            self._html(product_html(book) if book else "<h1>Not found</h1>", 200 if book else 404)
        elif len(parts) == 2 and parts[0] == "book" and parts[1].endswith(".html"):
            book = next((b for b in BOOKS if slug(b["title"]) == parts[1][:-5]), None)
            self._html(product_html(book) if book else "<h1>Not found</h1>", 200 if book else 404)
        elif len(parts) == 2 and parts[0] == "category" and parts[1].endswith(".html"):
            category = parts[1][:-5].replace("-", " ").title()
            maximum = (query.get("max") or ["0"])[0]
            self._html(category_html(category, "£" + maximum))
        else:
            self._html("<h1>Local catalogue</h1><p>Books for deterministic reuse tests.</p>")


@pytest.fixture(scope="module")
def catalogue():
    with http.server.ThreadingHTTPServer(("127.0.0.1", 0), CatalogueHandler) as server:
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        yield f"http://127.0.0.1:{server.server_port}"
        server.shutdown()
        thread.join()


def price2_code(base: str) -> str:
    return ("def run(page, params):\n"
            "    cat = params['category'].lower().replace(' ', '-')\n"
            "    slug = params['title'].lower().replace(' ', '-')\n"
            f"    goto(page, {base!r} + '/product/' + cat + '/' + slug + '.html')\n"
            "    return read_field(page, 'p.price')")


def price1_code(base: str) -> str:
    return ("def run(page, params):\n"
            "    slug = params['title'].lower().replace(' ', '-')\n"
            f"    goto(page, {base!r} + '/book/' + slug + '.html')\n"
            "    return read_field(page, 'p.price')")


def filter_code(base: str) -> str:
    return ("def run(page, params):\n"
            "    cat = params['category'].lower().replace(' ', '-')\n"
            "    maximum = re.sub(r'[^0-9.]', '', params['max_price'])\n"
            f"    goto(page, {base!r} + '/category/' + cat + '.html?max=' + maximum)\n"
            "    return read_field(page, 'p.result-title')")


def author_code(base: str) -> str:
    return ("def run(page, params):\n"
            "    slug = params['title'].lower().replace(' ', '-')\n"
            f"    goto(page, {base!r} + '/book/' + slug + '.html')\n"
            "    return read_field(page, 'p.author').split(':', 1)[-1].strip()")


def clean_phrase(text: str) -> str:
    return text.strip().strip("'\"“”‘’").strip()


def task_title(task: str) -> str | None:
    quoted = re.search(r"book\s+[\"'“”‘’](.+?)[\"'“”‘’]", task, re.I)
    if quoted:
        return clean_phrase(quoted.group(1))
    patterns = [
        r"book\s+(.+?)\s+cost\s*\?",
        r"book\s+(.+?)\s*\?\s*$",
    ]
    for pat in patterns:
        m = re.search(pat, task, re.I)
        if m:
            return clean_phrase(m.group(1))
    return None


def task_category(task: str) -> str | None:
    for pat in (r"in\s+the\s+(.+?)\s+category", r"first\s+(.+?)\s+book"):
        m = re.search(pat, task, re.I)
        if m:
            return clean_phrase(m.group(1))
    return None


def task_max_price(task: str) -> str | None:
    m = re.search(r"under\s*([£$€]?\s*\d+(?:\.\d+)?)", task, re.I)
    return m.group(1).replace(" ", "") if m else None


def extract_slots(task: str, kind: str) -> dict:
    if kind == "price2":
        return {"category": task_category(task) or "", "title": task_title(task) or ""}
    if kind == "filter":
        return {"category": task_category(task) or "", "max_price": task_max_price(task) or ""}
    return {"title": task_title(task) or ""}


def expected_answer(task: str) -> str | None:
    title = task_title(task)
    if "who wrote" in task.casefold() and title:
        book = book_by_title(title)
        return book and book["author"]
    if "under" in task.casefold() and "first" in task.casefold():
        category, maximum = task_category(task), task_max_price(task)
        return first_under(category, maximum) if category and maximum else None
    if title and "cost" in task.casefold():
        book = book_by_title(title, task_category(task))
        return book and book["price"]
    return None


def result(payload, usd=0.0):
    return {"json": payload, "text": json.dumps(payload), "usd": usd, "latency_s": 0.0}


class CountingModel:
    """Fake writer/matcher plus an independent rule-based verifier implemented from the fixture data."""

    def __init__(self, world):
        self.world = world
        self.calls = []

    def __call__(self, model, system, user, **kw):
        if system is sg.MATCHER:
            self.calls.append("match")
            return result(self.world.matcher(user.split("New task: ", 1)[1].split("\n", 1)[0])
                          if self.world.matcher else {"key": "", "params": {}, "reason": "no fit"})
        if system is sg.VERIFIER:
            self.calls.append("verify")
            verdict = self.verify(user)
            return result(verdict, 0.0)
        self.calls.append("write")
        kind = "author" if "who wrote" in user.casefold() else self.world.shape_kind
        code = {"price1": price1_code, "price2": price2_code, "filter": filter_code,
                "author": author_code}[kind](self.world.base)
        shape = {"price1": "price of the book {title}",
                 "price2": "price of the book {title} in category {category}",
                 "filter": "first {category} book under {max_price}",
                 "author": "author of the book {title}"}[kind]
        return result({"shape": shape, "params": extract_slots(self.world.current_task, kind), "code": code}, 0.0)

    def verify(self, user: str) -> dict:
        task = user.split("Task: ", 1)[1].split("\n", 1)[0]
        line = user.split("Answer returned: ", 1)[1].split("\n", 1)[0]
        try:
            answer = ast.literal_eval(line)
        except (SyntaxError, ValueError):
            answer = line
        page = user.split("Page text (headings first):\n", 1)[1]
        expected = expected_answer(task)
        ok = bool(expected and answer == expected and expected in page) and not self.world.reject_verifier
        return {"verdict": "pass" if ok else "fail",
                "answer_span": expected if ok else "",
                "reason": "fixture data agrees" if ok else "fixture data rejects this answer",
                "next": ""}


class LocalWorld:
    def __init__(self, monkeypatch, tmp_path, base):
        self.base = base
        self.site = urlsplit(base).netloc
        self.tmp = tmp_path
        self.shape_kind = "price1"
        self.shape_key = ""
        self.matcher = None
        self.current_task = ""
        self.reject_verifier = False
        monkeypatch.setattr(store, "DB", tmp_path / "atlas.db")
        monkeypatch.setattr(sg, "OUT", tmp_path / "generated")
        real_write_file = sg.write_file

        def write_file(site, task_text, code, shot):
            safe_site = "fixture" if any(c in site for c in ":#") else site
            return real_write_file(safe_site, task_text, code, shot)

        monkeypatch.setattr(sg, "write_file", write_file)  # the ephemeral port is not a valid Windows path component
        monkeypatch.setenv("ATLAS_HTTP", "0")
        monkeypatch.setenv("ATLAS_PATCH", "0")
        monkeypatch.setenv("ATLAS_MATCH_BATCH", "0")
        monkeypatch.setenv("ATLAS_SPEC", "0")
        monkeypatch.delenv("ATLAS_LOOK", raising=False)
        self.map = {"site": self.site, "base_url": base + "/", "version": 1,
                    "templates": [{"id": "page", "patterns": ["/{path}"], "regexes": [r"^/"],
                                   "fields": [], "lists": [], "kv": []}],
                    "connectors": [], "site_actions": [], "pages": [], "links": []}
        monkeypatch.setattr(store, "get", lambda site, version=None: self.map if site == self.site else None)
        monkeypatch.setattr(sg, "map_context", lambda *a, **kw: "MAP")
        c = store.conn()
        c.execute("INSERT INTO active VALUES (?, 1, 'now', 'test')", (self.site,))
        c.commit()
        self.model = CountingModel(self)
        monkeypatch.setattr(sg.llm, "call", self.model)

    def seed(self, kind: str, shape: str, slots: dict, example: str, answer: str) -> str:
        self.shape_kind = kind
        code = {"price1": price1_code, "price2": price2_code, "filter": filter_code}[kind](self.base)
        path = sg.write_file("fixture", example, code, 1)  # a valid generated script; the map key never enters its name
        if kind == "price2":
            donor_url = (self.base + "/product/" + slug(slots["category"]) + "/" + slug(slots["title"]) + ".html")
        elif kind == "filter":
            maximum = re.sub(r"[^0-9.]", "", slots["max_price"])
            donor_url = self.base + "/category/" + slug(slots["category"]) + ".html?max=" + maximum
        else:
            donor_url = self.base + "/book/" + slug(slots["title"]) + ".html"
        sig = {**sg.answer_sig(answer), "_final_url": donor_url,
               "_url_slot_map": sg.infer_url_slot_map(code, slots, donor_url)}
        key = store.save_shape(self.site, shape, "page", slots, str(path), sig, example)
        self.shape_key = key

        def matcher(task: str, kind=kind, key=key):
            return {"key": key, "params": extract_slots(task, kind), "reason": "fixture matcher"}

        self.matcher = matcher
        return key

    def task(self, text: str) -> dict:
        self.current_task = text
        return {"id": "local", "site": self.site, "start_url": self.base + "/", "task": text}


@pytest.fixture
def world(monkeypatch, tmp_path, catalogue):
    return LocalWorld(monkeypatch, tmp_path, catalogue)


def seed_price2(world):
    return world.seed("price2", "price of the book {title} in category {category}",
                      {"category": "Mystery", "title": "Sharp Objects"},
                      "In the Mystery category, what does the book 'Sharp Objects' cost?", "£18.20")


def seed_price1(world):
    return world.seed("price1", "price of the book {title}", {"title": "Sharp Objects"},
                      "What does the book 'Sharp Objects' cost?", "£18.20")


def seed_filter(world):
    return world.seed("filter", "first {category} book under {max_price}",
                      {"category": "Mystery", "max_price": "£20"},
                      "Which is the first Mystery book under £20?", "Sharp Objects")


def test_two_slot_category_and_title_reuses_shape_with_zero_matcher_and_writer_calls(world):
    seed_price2(world)
    got = sg.solve_script(world.task('In the Science category what does the book "The Silk Road" cost?'),
                          "fake", max_writes=1, reuse=True)
    assert got["verified"] and got["reuse"] == "shape" and got["answer"] == "£45.00"
    assert got["params"] == {"category": "Science", "title": "The Silk Road"}
    assert world.model.calls == ["verify"]


def test_minor_rewording_multi_slot_reuses_shape_deterministically(world):
    seed_price2(world)
    got = sg.solve_script(world.task("How much does the book 'The Silk Road' cost in the Science category?"),
                          "fake", max_writes=1, reuse=True)
    assert got["verified"] and got["reuse"] in ("shape", "intent") and got["answer"] == "£45.00", got
    assert got["params"] == {"category": "Science", "title": "The Silk Road"}
    assert world.model.calls == ["verify"]


def test_numeric_threshold_and_filter_slot_reuses_shape_deterministically(world):
    seed_filter(world)
    got = sg.solve_script(world.task("Which is the first science book, under £50?"), "fake",
                          max_writes=1, reuse=True)
    assert got["verified"] and got["reuse"] == "shape" and got["answer"] == "The Silk Road"
    assert got["params"] == {"category": "science", "max_price": "£50"}
    assert world.model.calls == ["verify"]


def test_quote_and_case_variation_reuses_shape_without_matcher_call(world):
    seed_price1(world)
    got = sg.solve_script(world.task("WHAT DOES THE BOOK “the silk road” COST?"), "fake",
                          max_writes=1, reuse=True)
    assert got["verified"] and got["reuse"] == "shape" and got["answer"] == "£45.00"
    assert got["params"] == {"title": "the silk road"}
    assert world.model.calls == ["verify"]


def test_different_intent_does_not_false_match_shape(world):
    seed_price1(world)
    world.matcher = lambda task: {"key": "", "params": {}, "reason": "different question kind"}
    got = sg.solve_script(world.task("Who wrote the book 'Sharp Objects'?"), "fake", max_writes=1, reuse=True)
    assert got["verified"] and got["answer"] == "Gillian Flynn"
    assert got["reuse"] is None
    assert "match" in world.model.calls and "write" in world.model.calls


def test_new_slot_value_still_requires_verifier_no_false_accept(world):
    seed_price1(world)
    world.reject_verifier = True
    got = sg.solve_script(world.task("What does the book 'The Silk Road' cost?"), "fake",
                          max_writes=1, reuse=True)
    assert not got["verified"] and got["answer"] is None
    assert "£45.00" not in str(got.get("answer"))
    assert world.model.calls.count("verify") >= 1


# --- Astra review regressions: polarity, state isolation, token fidelity, boundaries and iterative matching -------

def _text_span(text: str, value: str) -> tuple[int, int]:
    start = text.index(value)
    return start, start + len(value)


def test_cheapest_vs_most_expensive_vetoes_deterministic_reuse(monkeypatch):
    monkeypatch.setattr(store, "all_indexed", lambda: [])
    shapes = [{"key": "cheap", "shape": "cheapest {category} book", "slots": {"category": "Mystery"},
               "example_task": "Which Mystery book is cheapest in the catalogue?"}]
    hit, _, _, _ = drift.intent_candidate(
        {"task": "Which Science book is most expensive in the catalogue?"}, "example.test", shapes)
    assert hit is None


def test_under_vs_over_vetoes_deterministic_reuse(monkeypatch):
    monkeypatch.setattr(store, "all_indexed", lambda: [])
    shapes = [{"key": "under", "shape": "first {category} book under {max_price}",
               "slots": {"category": "Mystery", "max_price": "£20"},
               "example_task": "Which is the first Mystery book under £20 in the catalogue?"}]
    hit, _, _, _ = drift.intent_candidate(
        {"task": "Which is the first Science book over £50 in the catalogue?"}, "example.test", shapes)
    assert hit is None


def test_less_than_operator_never_matches_greater_than_operator():
    shapes = [{"key": "lt", "slots": {"max_price": "$20"},
               "example_task": "Which books are priced < $20?"}]
    assert sg.template_fill("Which books are priced > $50?", shapes) == (None, {})


def test_signed_numeric_slot_preserves_the_sign():
    shapes = [{"key": "sign", "slots": {"threshold": "+5"},
               "example_task": "Which readings are above +5?"}]
    hit, params = sg.template_fill("Which readings are above -2?", shapes)
    assert hit and params == {"threshold": "-2"}


def test_quoted_identifier_punctuation_is_preserved():
    shapes = [{"key": "title", "slots": {"title": "A&B"},
               "example_task": "What does the book 'A&B' cost?"}]
    hit, params = sg.template_fill("What does the book 'C++' cost?", shapes)
    assert hit and params == {"title": "C++"}
    hit, params = sg.template_fill('What does the book "Node.js" cost?', shapes)
    assert hit and params == {"title": "Node.js"}
    hit, params = sg.template_fill("What does the book 'x=y' cost?", shapes)
    assert hit and params == {"title": "x=y"}


def test_two_book_question_abstains_instead_of_binding_across_quote_and_clause(monkeypatch):
    monkeypatch.setattr(store, "all_indexed", lambda: [])
    shapes = [{"key": "price", "shape": "price of the book {title}", "slots": {"title": "Dune"},
               "example_task": "What does the book 'Dune' cost?"}]
    task = "What does the book 'Dune' cost, and what does the book 'Emma' cost?"
    assert sg.template_fill(task, shapes) == (None, {})
    hit, _, _, _ = drift.intent_candidate({"task": task}, "example.test", shapes)
    assert hit is None


def test_currency_slot_with_trailing_prose_is_rejected():
    shapes = [{"key": "lt", "slots": {"max_price": "$20"},
               "example_task": "Which books are priced < $20?"}]
    assert sg.template_fill("Which books are priced < $50 excluding shipping?", shapes) == (None, {})


def test_strict_and_inclusive_comparison_operators_do_not_match(monkeypatch):
    example, control, task = "score < 20", "score < 50", "score <= 50"
    assert same_static_cues(example, [_text_span(example, "20")], control, [_text_span(control, "50")])
    assert not same_static_cues(example, [_text_span(example, "20")], task, [_text_span(task, "50")])

    monkeypatch.setattr(store, "all_indexed", lambda: [])
    shapes = [{"key": "lt", "slots": {"threshold": "20"},
               "example_task": "For score < 20 rows, what count?"}]
    hit, _, _, _ = drift.intent_candidate({"task": "For score <= 50 rows, what count?"}, "example.test", shapes)
    assert hit is None


def test_ordering_cue_sequence_vetoes_intent_reuse(monkeypatch):
    monkeypatch.setattr(store, "all_indexed", lambda: [])
    shapes = [{"key": "ordered", "shape": "products for {category}", "slots": {"category": "Mystery"},
               "example_task": "List Mystery products by price ascending, rating descending"}]
    hit, _, _, _ = drift.intent_candidate(
        {"task": "List Science products by price descending, rating ascending"}, "example.test", shapes)
    assert hit is None


def test_ordering_cues_stay_paired_with_their_sort_fields():
    example = "List Mystery products by price ascending, rating descending"
    same = "List Science products by price ascending, rating descending"
    swapped = "List Science products by rating ascending, price descending"
    assert same_static_cues(example, [_text_span(example, "Mystery")], same, [_text_span(same, "Science")])
    assert not same_static_cues(example, [_text_span(example, "Mystery")], swapped, [_text_span(swapped, "Science")])


def test_moved_host_numeric_value_does_not_match_inside_signed_number(monkeypatch, tmp_path):
    path = tmp_path / "shape.py"
    path.write_text("def run(page, params):\n    return None", encoding="utf-8")
    old_task = "Show rows where score is above 5"
    new_task = "Show rows where score is above -5"
    shape = {"key": "k", "shape": "rows above {threshold}", "slots": {"threshold": "5"},
             "example_task": old_task, "path": str(path)}
    monkeypatch.setattr(store, "all_indexed", lambda: [
        {"site": "old.example.com", "task_key": old_task, "shape_key": "k", "params": {"threshold": "5"}}])
    monkeypatch.setattr(store, "indexed_task", lambda site, key, contract_key="", **_kw: (
        {**shape, "params": {"threshold": "5"}} if site == "old.example.com" and key == old_task else None
    ))
    hit, _, _, _ = drift.intent_candidate({"task": new_task}, "new.example.com", [])
    assert hit is None


def test_matcher_numeric_value_does_not_match_inside_signed_number():
    shape = {"key": "score", "shape": "rows above {threshold}", "slots": {"threshold": "5"},
             "example_task": "Show rows where score is above 5"}
    task = {"task": "Show rows where score is above -5"}
    hit, _, _ = sg._check_match(task, [shape], {"key": "score", "params": {"threshold": "5"}, "reason": "test"})
    assert hit is None
    hit, params, _ = sg._check_match(task, [shape], {"key": "score", "params": {"threshold": "-5"}, "reason": "test"})
    assert hit is shape and params == {"threshold": "-5"}

    longer = {"task": "Show rows where score is above 50"}
    hit, _, _ = sg._check_match(longer, [shape], {"key": "score", "params": {"threshold": "5"}, "reason": "test"})
    assert hit is None


def test_numeric_value_does_not_match_inside_thousands_separator():
    shape = {"key": "score", "shape": "rows above {threshold}", "slots": {"threshold": "500"},
             "example_task": "Show rows where score is above 500"}
    task = {"task": "Show rows where score is above 1,500"}
    hit, _, _ = sg._check_match(task, [shape], {"key": "score", "params": {"threshold": "500"}, "reason": "test"})
    assert hit is None
    hit, params, _ = sg._check_match(task, [shape], {"key": "score", "params": {"threshold": "1,500"}, "reason": "test"})
    assert hit is shape and params == {"threshold": "1,500"}


@pytest.mark.parametrize("sign", ["−", "–"])
def test_unicode_minus_binds_as_signed_number(sign):
    shapes = [{"key": "sign", "shape": "rows above {threshold}", "slots": {"threshold": "-5"},
               "example_task": "Show rows where score is above -5"}]
    task_text = f"Show rows where score is above {sign}5"
    hit, params = sg.template_fill(task_text, shapes)
    assert hit and params == {"threshold": "-5"}
    hit, params, _ = sg._check_match({"task": task_text}, shapes, {
        "key": "sign", "params": {"threshold": "-5"}, "reason": "test"})
    assert hit is shapes[0] and params == {"threshold": "-5"}


def test_matcher_numeric_slot_with_trailing_prose_is_rejected():
    shape = {"key": "score", "shape": "rows above {threshold}", "slots": {"threshold": "20"},
             "example_task": "Show rows where score is above 20"}
    task = {"task": "Show rows where score is above 50 excluding outliers"}
    hit, _, _ = sg._check_match(task, [shape], {
        "key": "score", "params": {"threshold": "50 excluding outliers"}, "reason": "test"})
    assert hit is None


def test_unquoted_slot_containing_operator_without_whitespace_is_rejected(monkeypatch):
    monkeypatch.setattr(store, "all_indexed", lambda: [])
    shapes = [{"key": "condition", "slots": {"condition": "price > cost"},
               "example_task": "Show orders where price > cost"}]
    task = "Show orders where price<cost"
    assert sg.template_fill(task, shapes) == (None, {})
    hit, _, _, _ = drift.intent_candidate({"task": task}, "example.test", shapes)
    assert hit is None
    hit, _, _ = sg._check_match({"task": task}, shapes, {
        "key": "condition", "params": {"condition": "price<cost"}, "reason": "test"})
    assert hit is None


def test_unquoted_slot_cannot_cross_sentence_boundary():
    shapes = [{"key": "title", "slots": {"title": "Dune"},
               "example_task": "What does the book Dune cost?"}]
    task = "What does the book Dune. And for Emma cost?"
    assert sg.template_fill(task, shapes) == (None, {})
    hit, _, _ = sg._check_match({"task": task}, shapes, {
        "key": "title", "params": {"title": "Dune. And for Emma"}, "reason": "test"})
    assert hit is None


def test_excluding_shipping_vetoes_template_intent_and_matcher(monkeypatch):
    monkeypatch.setattr(store, "all_indexed", lambda: [])
    shapes = [{"key": "under", "shape": "first {category} book under {max_price}",
               "slots": {"category": "Mystery", "max_price": "$20"},
               "example_task": "Which is the first Mystery book under $20?"}]
    task_text = "Which is the first Science book under $50 excluding shipping?"
    assert sg.template_fill(task_text, shapes) == (None, {})
    hit, _, _, _ = drift.intent_candidate({"task": task_text}, "example.test", shapes)
    assert hit is None

    task = {"task": task_text}
    for maximum in ("$50", "$50 excluding shipping"):
        hit, _, _ = sg._check_match(task, shapes, {
            "key": "under", "params": {"category": "Science", "max_price": maximum}, "reason": "test"})
        assert hit is None


@pytest.mark.parametrize("modifier", ["excluding shipping", "except shipping", "including shipping",
                                      "plus shipping", "minus shipping", "+ shipping", "- shipping"])
def test_exclusion_inclusion_and_plus_minus_modifiers_are_static_cues(modifier):
    example, task = "books under $20", f"books under $50 {modifier}"
    assert not same_static_cues(example, [_text_span(example, "$20")], task, [_text_span(task, "$50")])


def test_long_template_returns_none_without_recursion_error():
    filler = " ".join(f"filler{i}" for i in range(1500))
    shapes = [{"key": "long", "slots": {"title": "Dune"},
               "example_task": f"What does {filler} the book 'Dune' cost?"}]
    assert sg.template_fill(f"What does {filler} the book 'Emma' cost?", shapes) == (None, {})


def _moved_host_shape(path):
    return {"key": "k", "shape": "price of the book {title}", "slots": {"title": "Dune"},
            "example_task": "What does the book 'Dune' cost?", "path": str(path)}


def test_moved_host_lookup_requires_same_login_state_and_a_different_bare_host(monkeypatch, tmp_path):
    path = tmp_path / "shape.py"
    path.write_text("def run(page, params):\n    return None", encoding="utf-8")
    task_text = "What does the book 'Dune' cost?"

    def row(site):
        return {"site": site, "task_key": task_text, "shape_key": "k", "params": {"title": "Dune"}}

    def hit(src_site, new_site):
        monkeypatch.setattr(store, "all_indexed", lambda: [row(src_site)])
        monkeypatch.setattr(store, "indexed_task", lambda site, key, contract_key="", **_kw: (
            {**_moved_host_shape(path), "params": {"title": "Dune"}}
            if site == src_site and key == task_text else None
        ))
        return drift.intent_candidate({"task": task_text}, new_site, [])[0]

    assert hit("old.example.com", "new.example.com") is not None
    assert hit("old.example.com#member", "new.example.com#member") is not None
    assert hit("old.example.com#member", "new.example.com") is None
    assert hit("old.example.com", "new.example.com#member") is None
    assert hit("old.example.com#member", "new.example.com#other") is None
    assert hit("example.com#member", "example.com") is None


def test_ambiguous_local_shape_tie_abstains_without_moved_host_fallthrough(monkeypatch, tmp_path):
    path = tmp_path / "shape.py"
    path.write_text("def run(page, params):\n    return None", encoding="utf-8")
    task_text = "What does the book 'Emma' cost?"
    shapes = [{**_moved_host_shape(path), "key": "a"}, {**_moved_host_shape(path), "key": "b"}]
    monkeypatch.setattr(store, "all_indexed", lambda: [
        {"site": "old.example.com", "task_key": task_text, "shape_key": "k", "params": {"title": "Emma"}}])
    monkeypatch.setattr(store, "indexed_task", lambda site, key, contract_key="", **_kw: (
        {**_moved_host_shape(path), "params": {"title": "Emma"}}
    ))
    hit, _, mode, _ = drift.intent_candidate({"task": task_text}, "new.example.com", shapes)
    assert hit is None and mode == ""
