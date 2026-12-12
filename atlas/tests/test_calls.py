"""Offline checks for the call-level speedups (21 Nov): batch match, speculative overlap of the match call, and
parallel candidate writes. Fake model, fake browser; no spend, no network. All three are off by default."""
import json
import threading
import time

import pytest

from atlas import scriptgen as sg
from atlas import store

SITE = "books.toscrape.com"
EX = "What does the book 'Sharp Objects' cost?"
SHAPES = [{"key": "k1", "shape": "price of the book {title}", "slots": {"title": "Sharp Objects"}, "example_task": EX,
           "path": "/x.py", "fixed": {}},
          {"key": "k2", "shape": "UPC of the book {title}", "slots": {"title": "Sharp Objects"},
           "example_task": "Give the UPC of the book 'Sharp Objects'.", "path": "/y.py", "fixed": {}}]


CODE = "def run(page, params):\n    return find_text(page, params['title'])"


def r(j, usd=0.001):
    return {"json": j, "text": "", "usd": usd, "latency_s": 0.01}


# --- 1. batch match -----------------------------------------------------------------------------------------------

def test_match_batch_applies_the_single_match_checks(monkeypatch):
    tasks = [{"id": "a", "site": SITE, "task": "How much is 'Tipping the Velvet'?"},
             {"id": "b", "site": SITE, "task": "Price of 'Soumission' please"},
             {"id": "c", "site": SITE, "task": "UPC for 'Sharp Objects'?"},
             {"id": "d", "site": SITE, "task": "Who wrote 'Sharp Objects'?"}]
    seen = []

    def call(model, system, user, **kw):
        seen.append((system, user))
        return r({"matches": [
            {"task": 1, "key": "k1", "params": {"title": "Tipping the Velvet"}},     # fine
            {"task": "2", "key": "k1", "params": {"title": "Submission"}},           # not verbatim in task 2
            {"task": 3, "key": "k2", "params": {"name": "Sharp Objects"}},           # wrong slot name
        ]})  # task 4 left out of the reply -> a miss
    monkeypatch.setattr(sg.llm, "call", call)
    got = sg.match_batch(tasks, SHAPES, "fake")
    assert len(seen) == 1 and seen[0][0] is sg.MATCHER_BATCH and "4. Who wrote" in seen[0][1]
    assert got[0][0]["key"] == "k1" and got[0][1] == {"title": "Tipping the Velvet"}
    assert got[1][0] is None and "verbatim" in got[1][2]
    assert got[2][0] is None and "slots" in got[2][2]
    assert got[3][0] is None and "no entry" in got[3][2]


def test_match_batch_value_must_be_in_its_own_task(monkeypatch):
    """A value copied from ANOTHER task of the batch is refused (each task is checked against its own text)."""
    tasks = [{"task": "How much is 'Tipping the Velvet'?"}, {"task": "How much is 'Soumission'?"}]
    monkeypatch.setattr(sg.llm, "call", lambda *a, **k: r({"matches": [
        {"task": 1, "key": "k1", "params": {"title": "Tipping the Velvet"}},
        {"task": 2, "key": "k1", "params": {"title": "Tipping the Velvet"}}]}))
    got = sg.match_batch(tasks, SHAPES, "fake")
    assert got[0][0] and got[1][0] is None


def test_match_batch_unreadable_reply_is_all_misses(monkeypatch):
    monkeypatch.setattr(sg.llm, "call", lambda *a, **k: {"json": None, "text": "??", "usd": 0.001, "latency_s": 0.1})
    assert [h for h, _, _ in sg.match_batch([{"task": "x"}, {"task": "y"}], SHAPES, "fake")] == [None, None]


# --- fake world for solve_script ----------------------------------------------------------------------------------

class World:
    """Fake model (by prompt kind) and fake browser keyed by the title slot. Records every call and run."""

    def __init__(self, monkeypatch, tmp_path):
        monkeypatch.setattr(store, "DB", tmp_path / "t.db")
        monkeypatch.setattr(sg, "OUT", tmp_path / "gen")
        m = {"site": SITE, "base_url": "https://books.toscrape.com/", "version": 1, "templates": [], "connectors": [],
             "site_actions": [], "pages": [], "links": []}
        monkeypatch.setattr(store, "get", lambda site: m)
        monkeypatch.setattr(sg, "map_context", lambda *a: "MAP")
        monkeypatch.setattr(sg, "final_template", lambda m, url: "book")
        c = store.conn()
        c.execute(f"INSERT INTO active VALUES ('{SITE}', 1, 'now', 'test')")
        c.commit()
        self.pages = {"Sharp Objects": "£47.82", "Tipping the Velvet": "£53.74", "Soumission": "£50.10"}
        self.calls, self.runs, self.lock, self.tmp = [], [], threading.Lock(), tmp_path
        self.match = None          # matcher reply
        self.verdict = lambda answer: "pass"
        self.write_delay = {}      # writer id -> seconds
        self.write_title = lambda wid: "Sharp Objects"  # the slot value the writer's script runs with
        monkeypatch.setattr(sg.llm, "call", self.call)
        monkeypatch.setattr(sg, "execute", self.execute)
        monkeypatch.setattr(sg, "_code_of", lambda p: "CODE")
        sg.BACKGROUND.clear()

    def call(self, model, system, user, **kw):
        if system is sg.MATCHER:
            kind, j = "match", dict(self.match or {"key": ""})
        elif system is sg.MATCHER_BATCH:
            kind, j = "match_batch", {"matches": [{"task": 1, **(self.match or {"key": ""})}]}
        elif system is sg.VERIFIER:
            ans = user.split("Answer returned: ")[1].split("\n")[0].strip("'")
            kind, j = "verify", {"verdict": self.verdict(ans), "answer_span": "", "reason": "fake", "next": ""}
        else:
            wid = 2 if sg.DIVERSE in user else 1
            kind = f"write{wid}" if kw.get("tag", "").count(":p") else "write"
            time.sleep(self.write_delay.get(wid, 0))
            j = {"shape": "price of the book {title}", "params": {"title": self.write_title(wid)},
                 "code": CODE}
        with self.lock:
            self.calls.append(kind)
        return r(j, usd={"match": 0.001, "match_batch": 0.002, "verify": 0.005}.get(kind, 0.0128))

    def execute(self, path, key=None, params=None, timeout=90):
        title = (params or {}).get("title")
        with self.lock:
            self.runs.append((str(path), title))
        time.sleep(0.05)
        ans = self.pages.get(title, "")
        return {"answer": ans or None, "final_url": "https://books.toscrape.com/catalogue/x/index.html",
                "final_text": f"{title} {ans} In stock", "error": None if ans else "not found", "run_s": 0.05,
                "requests": []}

    def seed(self, shapes=SHAPES):
        for s in shapes:  # the script files only need to exist; the fake browser never reads them
            path = self.tmp / s["path"].strip("/")
            path.write_text("# fake", encoding="utf-8")
            store.save_shape(SITE, s["shape"], "book", s["slots"], str(path), sg.answer_sig("£47.82"), s["example_task"])

    def task(self, text, tid="t"):
        return {"id": tid, "site": SITE, "start_url": "https://books.toscrape.com/", "task": text}


@pytest.fixture
def world(monkeypatch, tmp_path):
    for k in ("ATLAS_MATCH_BATCH", "ATLAS_SPEC", "ATLAS_SPEC_WRITE", "ATLAS_WRITES_PARALLEL"):
        monkeypatch.delenv(k, raising=False)
    return World(monkeypatch, tmp_path)


def test_prematch_replaces_the_match_call_when_on(world, monkeypatch):
    world.seed()
    k1 = next(s["key"] for s in store.shapes_for(SITE) if s["shape"].startswith("price"))
    world.match = {"key": k1, "params": {"title": "Tipping the Velvet"}}
    t = world.task("How much is 'Tipping the Velvet' to buy?")
    bm = sg.BatchMatches()
    assert sg.prematch([t, world.task(EX)], "fake", bm) == {SITE: 1}  # the example wording is filled by pattern
    assert world.calls == ["match_batch"]
    monkeypatch.setenv("ATLAS_MATCH_BATCH", "1")
    with sg.batch_matches(bm):
        got = sg.solve_script(t, "fake", reuse=True)
    assert got["reuse"] == "shape" and got["match"]["by"] == "batch" and got["answer"] == "£53.74"
    bm.settle([got])
    assert world.calls == ["match_batch", "verify"] and got["usd"] == pytest.approx(0.002 + 0.005)


def test_prematch_skips_only_an_exact_repeat_with_the_same_output_contract(world, monkeypatch):
    world.seed()
    task = world.task("How much is 'Tipping the Velvet' to buy?")
    priced = {**task, "answer_format": "decimal"}
    shape = store.shapes_for(SITE)[0]

    def indexed(site, text, contract_key="", **kwargs):
        return shape if contract_key == sg.contract.output_contract_key(priced) else None

    monkeypatch.setattr(store, "indexed_task", indexed)
    assert sg.prematch([priced], "fake", sg.BatchMatches()) == {}
    assert sg.prematch([task], "fake", sg.BatchMatches()) == {SITE: 1}
    assert world.calls == ["match_batch"]


def test_prematch_is_ignored_when_off(world):
    world.seed()
    k1 = next(s["key"] for s in store.shapes_for(SITE) if s["shape"].startswith("price"))
    world.match = {"key": k1, "params": {"title": "Tipping the Velvet"}}
    t = world.task("How much is 'Tipping the Velvet' to buy?")
    bm = sg.BatchMatches()
    sg.prematch([t], "fake", bm)
    with sg.batch_matches(bm):
        got = sg.solve_script(t, "fake", reuse=True)
    assert got["match"]["by"] == "model" and world.calls == ["match_batch", "match", "verify"]


def test_prematch_is_not_read_outside_its_batch(world, monkeypatch):
    world.seed()
    world.match = {"key": ""}
    t = world.task("How much is 'Tipping the Velvet' to buy?")
    sg.prematch([t], "fake", sg.BatchMatches())
    monkeypatch.setenv("ATLAS_MATCH_BATCH", "1")
    assert sg.solve_script(t, "fake", reuse=True)["match"]["by"] == "model"


def _batch_on(monkeypatch):
    monkeypatch.setenv("ATLAS_MATCH_BATCH", "1")
    monkeypatch.setenv("ATLAS_HTTP", "0")  # no HTTP compile thread after an exact replay


def test_batch_match_answers_do_not_outlive_their_batch(world, monkeypatch):
    """A batch answer no task of that batch used must not be read by a later solve: the library may have moved on
    (here: the batch said "no shape fits", a later match finds one) and that call's $ was already spent."""
    from atlas import batch
    world.seed()
    _batch_on(monkeypatch)
    t = world.task("How much is 'Tipping the Velvet' to buy?")
    world.match = {"key": ""}
    batch.solve_batch([t], "fake", concurrency=1, solve=lambda x: {"usd": 0.0, "llm_calls": 0},
                      reusable=lambda x: False)
    world.match = {"key": next(s["key"] for s in store.shapes_for(SITE) if s["shape"].startswith("price")),
                   "params": {"title": "Tipping the Velvet"}}
    got = sg.solve_script(t, "fake", reuse=True)
    assert got["match"]["by"] == "model" and got["reuse"] == "shape" and got["answer"] == "£53.74"


def test_batch_match_spend_goes_only_to_the_tasks_that_used_it(world, monkeypatch):
    """An exact repeat replays with no match call: it is left out of the batch call and is charged nothing for it;
    the task that used the batch answer pays the whole call."""
    from atlas import batch
    world.seed()
    _batch_on(monkeypatch)
    k1 = next(s["key"] for s in store.shapes_for(SITE) if s["shape"].startswith("price"))
    again = world.task("How much is 'Tipping the Velvet' to buy?", "again")
    new = world.task("How much is 'Soumission' to buy?", "new")
    world.match = {"key": k1, "params": {"title": "Tipping the Velvet"}}
    monkeypatch.delenv("ATLAS_MATCH_BATCH")
    assert sg.solve_script(again, "fake", reuse=True)["reuse"] == "shape"  # now in the task index
    monkeypatch.setenv("ATLAS_MATCH_BATCH", "1")
    world.calls.clear()
    world.match = {"key": k1, "params": {"title": "Soumission"}}
    rs = batch.solve_batch([new, again], "fake", concurrency=1)
    assert rs[1]["reuse"] == "exact" and rs[1]["usd"] == 0 and rs[1]["llm_calls"] == 0
    assert rs[0]["match"]["by"] == "batch" and rs[0]["answer"] == "£50.10"
    assert world.calls == ["match_batch", "verify"]
    assert rs[0]["usd"] == pytest.approx(0.002 + 0.005) and rs[0]["llm_calls"] == pytest.approx(2)


def test_batch_match_split_between_the_tasks_that_used_it(world, monkeypatch):
    from atlas import batch
    world.seed()
    _batch_on(monkeypatch)
    monkeypatch.setattr(sg.drift, "INTENT_ON", lambda: False)
    ts = [world.task("How much is 'Soumission' to buy?", "a"), world.task("How much is 'Soumission' now?", "b")]
    world.match = {"key": ""}  # task 1: no shape fits; task 2: no entry, a miss -- both used it, both write
    rs = batch.solve_batch(ts, "fake", concurrency=1, reusable=lambda x: False)
    assert [r["match"]["by"] for r in rs] == ["batch", "batch"] and world.calls.count("match_batch") == 1
    cost = {"match_batch": 0.002, "verify": 0.005}
    assert sum(r["usd"] for r in rs) == pytest.approx(sum(cost.get(k, 0.0128) for k in world.calls))
    assert [round(r["llm_calls"] % 1, 3) for r in rs] == [0.5, 0.5]


def test_batch_match_nobody_used_stays_in_the_batch_total(world, monkeypatch):
    from atlas import batch
    world.seed()
    _batch_on(monkeypatch)
    ts = [world.task("How much is 'Soumission' to buy?", "a")]
    rs = batch.solve_batch(ts, "fake", concurrency=1, solve=lambda x: {"usd": 0.0, "llm_calls": 0},
                           reusable=lambda x: False)
    assert world.calls == ["match_batch"]
    assert rs[0]["usd"] == pytest.approx(0.002) and rs[0]["wasted_usd"] == pytest.approx(0.002)


def test_shape_eval_batch_rows_carry_their_batch_match_share(world, monkeypatch):
    """shape_eval --batch writes a row only after solve_batch settled the batch match call it used."""
    import eval.dev3
    import eval.fault
    from eval import shape_eval
    world.seed()
    _batch_on(monkeypatch)
    monkeypatch.setattr(eval.dev3, "grade", lambda task, r: {"pass": True, "reason": "fake"})
    monkeypatch.setattr(eval.fault, "fault_of", lambda task, r, ok: (None, None))
    k1 = next(s["key"] for s in store.shapes_for(SITE) if s["shape"].startswith("price"))
    world.match = {"key": k1, "params": {"title": "Soumission"}}
    t = {**world.task("How much is 'Soumission' to buy?", "new"), "variant": "original", "base_id": "new",
         "kind": "value"}
    first, rows = [], []
    out = world.tmp / "shape-rows.jsonl"
    shape_eval.batch_phase([t], "B", "fake", 1, lambda r, log: first.append((r, log)) or r, rows.extend,
                           journal_out=out)
    assert len(first) == 1 and first[0][1] is False  # written locally at once, shared log only once settled
    assert len(rows) == 1 and rows[0]["match"]["by"] == "batch" and "batch" not in rows[0]
    assert rows[0]["usd"] == pytest.approx(0.002 + 0.005) and rows[0]["llm_calls"] == pytest.approx(2)
    journal = [json.loads(line) for line in shape_eval.batch_journal_path(out).read_text(encoding="utf-8").splitlines()]
    assert len(journal) == 1 and journal[0]["batch_id"] == rows[0]["batch_id"]
    assert journal[0]["phase"] == "B" and journal[0]["model"] == "fake" and journal[0]["usd"] == pytest.approx(0.002)


def test_shape_eval_resettle_rewrites_the_first_write(tmp_path):
    from eval import shape_eval
    out = tmp_path / "r.jsonl"
    rows = [{"phase": "A", "task_id": "a", "usd": 1.0}, {"phase": "B", "task_id": "b", "usd": 0.002}]
    out.write_text("".join(json.dumps(r) + "\n" for r in rows))
    shape_eval.resettle(rows, [{"phase": "B", "task_id": "b", "usd": 0.007}], out)
    got = [json.loads(line) for line in out.read_text().splitlines()]
    assert got == rows and [r["usd"] for r in got] == [1.0, 0.007]


def test_concurrent_resettle_preserves_other_process_rows(tmp_path):
    """Another --tasks process may have appended to the same JSONL after this process loaded it: resettle must
    update only its own rows in the current file, never rewrite the file from this process's stale memory."""
    from eval import shape_eval
    out = tmp_path / "r.jsonl"
    own0 = {"phase": "A", "task_id": "own", "usd": 0.005, "settled": False}
    other = {"phase": "A", "task_id": "other", "usd": 0.004, "settled": True}
    rows = [dict(own0)]  # this process's memory, loaded before the other process appended
    out.write_text(json.dumps(own0) + "\n" + json.dumps(other) + "\n", encoding="utf-8")
    shape_eval.resettle(rows, [{"phase": "A", "task_id": "own", "usd": 0.007, "settled": True}], out)
    got = [json.loads(line) for line in out.read_text(encoding="utf-8").splitlines()]
    by = {(r["phase"], r["task_id"]): r for r in got}
    assert by[("A", "own")]["usd"] == 0.007 and by[("A", "other")] == other


def test_resume_does_not_treat_provisional_row_as_final(tmp_path):
    """A row written before batch settlement is not a completed task on resume; final and legacy rows are."""
    from eval import shape_eval
    rows = [{"phase": "A", "task_id": "legacy-final"},
            {"phase": "A", "task_id": "settled-final", "settled": True},
            {"phase": "A", "task_id": "provisional", "settled": False},
            {"phase": "A", "task_id": "old-provisional", "provisional": True}]
    assert shape_eval.done_keys(rows) == {("A", "legacy-final"), ("A", "settled-final")}
    out = tmp_path / "r.jsonl"
    stale = {"phase": "A", "task_id": "rerun", "settled": False, "usd": 0.005}
    other = {"phase": "A", "task_id": "other", "settled": True, "usd": 0.004}
    out.write_text(json.dumps(stale) + "\n" + json.dumps(other) + "\n", encoding="utf-8")
    final = {"phase": "A", "task_id": "rerun", "settled": True, "usd": 0.0}
    shape_eval.upsert_row(out, final)
    assert [json.loads(line) for line in out.read_text(encoding="utf-8").splitlines()] == [final, other]


def test_unused_match_spend_recorded_when_trigger_hits_budget_exceeded(world, monkeypatch):
    """If the task that triggered an unused batch match hits the spend cap, the paid match call still becomes an
    explicit bookkeeping row (not a normal failed task row, and not invisible eval spend)."""
    from atlas import llm
    from eval import shape_eval
    world.seed()
    _batch_on(monkeypatch)
    task = {**world.task("How much is 'Soumission' to buy?", "trigger"), "variant": "original",
            "base_id": "trigger", "kind": "value"}

    def capped(*a, **k):
        raise llm.BudgetExceeded("cap")

    monkeypatch.setattr(shape_eval, "run_one", capped)
    settled = []
    shape_eval.batch_phase([task], "A", "fake", 1, lambda r, log=True: r, settled.extend)
    assert world.calls == ["match_batch"] and len(settled) == 1
    row = settled[0]
    assert row["bookkeeping"] == "batch_match_spend" and row["parent_task_id"] == "trigger"
    assert row["task_id"] != "trigger" and row["budget_exceeded"] is True and row["settled"] is True
    assert row["usd"] == pytest.approx(0.002) and row["llm_calls"] == pytest.approx(1)
    assert row["correct"] is None and row["fault"] == "bookkeeping"
    assert "not counted as task outcomes" in shape_eval.summarize(settled)


def test_failure_bundle_reflects_settled_batch_spend(world, tmp_path, monkeypatch):
    """A failure bundle is written before batch settlement; resettle patches its spend to the final row's spend."""
    import eval.dev3
    import eval.fault
    from eval import bundles, shape_eval
    world.seed()
    _batch_on(monkeypatch)
    monkeypatch.setattr(eval.dev3, "grade", lambda task, r: {"pass": False, "reason": "fake failure"})
    monkeypatch.setattr(eval.fault, "fault_of", lambda task, r, ok: ("ours", None))
    monkeypatch.setattr(shape_eval, "BUNDLES", {"dir": str(tmp_path / "bundles"), "run_id": "run"})
    k1 = next(s["key"] for s in store.shapes_for(SITE) if s["shape"].startswith("price"))
    world.match = {"key": k1, "params": {"title": "Soumission"}}
    task = {**world.task("How much is 'Soumission' to buy?", "t"), "variant": "original", "base_id": "t",
            "kind": "value"}
    settled = []
    shape_eval.batch_phase([task], "B", "fake", 1, lambda r, log=True: r, settled.extend)
    assert len(settled) == 1 and settled[0]["usd"] == pytest.approx(0.007)
    path = bundles.bundle_path(tmp_path / "bundles", "run", "B_t")
    spend = json.loads(path.read_text(encoding="utf-8"))["atlas_spend"]
    assert spend == {"llm_calls": settled[0]["llm_calls"], "usd": settled[0]["usd"]}


def test_settled_shares_preserve_exact_usd_and_call_totals():
    """60 consumers of one $0.002 call must still settle to exactly $0.002 and exactly 1 call in aggregate."""
    from decimal import Decimal
    bm = sg.BatchMatches()
    bm.calls.append({"usd": 0.002, "latency_s": 0.1, "n": 60, "by": None})
    rs = [{"match_batch_call": 0, "usd": 0.0, "llm_calls": 0.0} for _ in range(60)]
    bm.settle(rs)
    assert sum(Decimal(str(r["usd"])) for r in rs) == Decimal("0.002")
    assert sum(Decimal(str(r["llm_calls"])) for r in rs) == Decimal("1")
    assert rs[0]["usd"] == pytest.approx(0.000053) and rs[0]["llm_calls"] == pytest.approx(0.056)
    assert all(r["usd"] == pytest.approx(0.000033) and r["llm_calls"] == pytest.approx(0.016) for r in rs[1:])


def test_batch_match_rounds_ledger_total_before_splitting():
    """The Luna 420-input/15-output-token case is $0.0000495: settle the ledger-rounded $0.000049, not $0.000050."""
    from decimal import Decimal
    raw = sg.llm.cost("gpt-6-luna", {"input_tokens": 420, "output_tokens": 15})
    ledger = round(raw, 6)
    assert raw == pytest.approx(0.0000495) and ledger == pytest.approx(0.000049)
    bm = sg.BatchMatches()
    bm.calls.append({"usd": raw, "latency_s": 0.1, "n": 2, "by": None})
    rs = [{"match_batch_call": 0, "usd": 0.0, "llm_calls": 0.0} for _ in range(2)]
    bm.settle(rs)
    assert sum(Decimal(str(r["usd"])) for r in rs) == Decimal(str(ledger))
    assert sum(Decimal(str(r["llm_calls"])) for r in rs) == Decimal("1")


def test_numeric_batch_match_key_is_a_paid_miss_and_never_retried(world, monkeypatch):
    """Malformed matcher output is still a paid call: it is journaled, becomes a miss, and does not fall through
    to an unplanned second single-task match call."""
    from atlas import batch
    world.seed()
    _batch_on(monkeypatch)
    world.match = {"key": 123, "params": {"title": "Soumission"}}
    t = world.task("How much is 'Soumission' to buy?", "bad-key")
    journal = []
    rs = batch.solve_batch([t], "fake", concurrency=1, batch_id="batch-test", match_journal=journal.append)
    assert len(journal) == 1 and journal[0]["usd"] == pytest.approx(0.002)
    assert journal[0]["batch_id"] == "batch-test" and journal[0]["call"] == 0
    assert world.calls.count("match_batch") == 1 and "match" not in world.calls
    assert rs[0]["match"]["by"] == "batch" and rs[0]["match"]["key"] is None
    assert rs[0]["usd"] == pytest.approx(0.002 + 0.0128 + 0.005)


def test_batch_match_charge_is_registered_before_reply_validation(world, monkeypatch):
    """Even if reply validation itself fails, the completed paid LLM call is already in BatchMatches/journal."""
    world.seed()
    world.match = {"key": "k1", "params": {"title": "Soumission"}}

    def invalid_reply(*a, **k):
        raise ValueError("malformed matcher payload")

    monkeypatch.setattr(sg, "_check_match", invalid_reply)
    journal = []
    bm = sg.BatchMatches(batch_id="batch-invalid", on_call=journal.append)
    t = world.task("How much is 'Soumission' to buy?", "invalid")
    sg.prematch([t], "fake", bm, by=0, by_task=t)
    assert len(journal) == 1 and journal[0]["usd"] == pytest.approx(0.002)
    assert len(bm.calls) == 1 and bm.calls[0]["usd"] == pytest.approx(0.002)
    pre = bm.take(SITE, t["task"])
    assert pre["key"] is None and "invalid" in pre["reason"]


def test_jsonl_lock_is_process_owned_and_covers_reads(tmp_path):
    """Aged lock files are never evicted while held; a killed holder's OS lock is released; readers block too."""
    import os
    import subprocess
    import sys
    from pathlib import Path

    from eval import shape_eval

    out = tmp_path / "rows.jsonl"
    out.write_text("", encoding="utf-8")
    lock = Path(str(out) + ".lock")
    lock.write_bytes(b"\0")
    old = time.time() - 3600
    os.utime(lock, (old, old))
    ready = tmp_path / "ready"
    atlas = Path(__file__).resolve().parents[1]
    script = (
        "import sys,time\n"
        "from pathlib import Path\n"
        "from eval.shape_eval import _jsonl_lock\n"
        "with _jsonl_lock(Path(sys.argv[1]), timeout=10):\n"
        "    Path(sys.argv[2]).write_text('ready')\n"
        "    time.sleep(float(sys.argv[3]))\n"
    )

    def holder(seconds):
        ready.unlink(missing_ok=True)
        proc = subprocess.Popen([sys.executable, "-c", script, str(out), str(ready), str(seconds)],
                                cwd=atlas, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE, text=True)
        deadline = time.time() + 5
        while time.time() < deadline and not ready.exists() and proc.poll() is None:
            time.sleep(0.02)
        if not ready.exists():
            err = proc.stderr.read() if proc.poll() is not None else "child did not take the lock"
            proc.kill()
            proc.wait()
            raise AssertionError(err)
        return proc

    proc = holder(0.7)
    t0 = time.perf_counter()
    assert shape_eval.read_rows(out, timeout=5) == []
    assert time.perf_counter() - t0 >= 0.3  # the reader waited for the other process's lock, not an mtime eviction
    proc.wait(timeout=5)
    assert lock.exists()

    proc = holder(30)
    proc.kill()
    proc.wait(timeout=5)
    with shape_eval._jsonl_lock(out, timeout=5):
        pass  # the OS released the lock when the holder died; no stale-lock deletion was needed
    assert lock.exists()


def test_atomic_write_retries_transient_windows_replace_denial(tmp_path, monkeypatch):
    from eval import shape_eval
    target = tmp_path / "rows.jsonl"
    real_replace = shape_eval.os.replace
    calls = []

    def flaky_replace(src, dst):
        calls.append((src, dst))
        if len(calls) == 1:
            err = PermissionError(13, "sharing violation")
            err.winerror = 5
            raise err
        return real_replace(src, dst)

    monkeypatch.setattr(shape_eval.os, "replace", flaky_replace)
    shape_eval._atomic_write(target, "ok\n")
    assert target.read_text(encoding="utf-8") == "ok\n" and len(calls) == 2


def test_resume_settles_provisional_row_from_batch_journal(tmp_path):
    """Resume finalizes the durable paid measurement instead of rerunning it as a zero-cost exact replay."""
    from eval import shape_eval
    out = tmp_path / "rows.jsonl"
    original = {"phase": "A", "task_id": "paid", "path": "write", "correct": True, "verified": True,
                "usd": 0.0128, "llm_calls": 1, "solve_usd": 0.0128, "solve_llm_calls": 1,
                "provisional": True, "settled": False, "batch_id": "batch-dead", "batch_pid": 99999999,
                "batch_task_index": 0, "match_batch_call": 0}
    out.write_text(json.dumps(original) + "\n", encoding="utf-8")
    shape_eval.append_batch_journal(out, {"record_type": "batch_match_call", "batch_id": "batch-dead", "call": 0,
                                          "usd": 0.002, "llm_calls": 1, "latency_s": 0.1, "by": 0,
                                          "pid": 99999999, "task_ids": ["paid"], "task_meta": []})
    got = shape_eval.reconcile_provisional_rows(out)
    assert len(got) == 1 and got[0]["settled"] is True and got[0]["settlement"] == "journal"
    assert got[0]["path"] == "write" and got[0]["usd"] == pytest.approx(0.0148)
    assert got[0]["llm_calls"] == pytest.approx(2)
    assert ("A", "paid") in shape_eval.done_keys(got)
    on_disk = [json.loads(line) for line in out.read_text(encoding="utf-8").splitlines()]
    assert on_disk[0]["usd"] == pytest.approx(0.0148)


def test_resume_provisional_row_without_journal_preserves_original_spend(tmp_path):
    """A legacy/interrupted row with no settlement journal still keeps its measured paid solve cost."""
    from eval import shape_eval
    out = tmp_path / "rows.jsonl"
    row = {"phase": "A", "task_id": "legacy", "path": "write", "correct": True, "usd": 0.0128, "llm_calls": 1,
           "provisional": True, "settled": False, "match_batch_call": 0}
    out.write_text(json.dumps(row) + "\n", encoding="utf-8")
    got = shape_eval.reconcile_provisional_rows(out)
    assert got[0]["usd"] == pytest.approx(0.0128) and got[0]["llm_calls"] == pytest.approx(1)
    assert got[0]["settlement"] == "journal_missing" and got[0]["path"] == "write"


def test_budget_interrupted_attempts_keep_unique_bookkeeping_rows(world, monkeypatch):
    """Two interrupted attempts on the same (phase, task) each keep their own $0.002 match charge."""
    from atlas import llm
    from eval import shape_eval
    world.seed()
    _batch_on(monkeypatch)
    task = {**world.task("How much is 'Soumission' to buy?", "trigger"), "variant": "original",
            "base_id": "trigger", "kind": "value"}

    def capped(*a, **k):
        raise llm.BudgetExceeded("cap")

    monkeypatch.setattr(shape_eval, "run_one", capped)
    settled = []
    for _ in range(2):
        shape_eval.batch_phase([task], "A", "fake", 1, lambda r, log=True: r, settled.extend)
    rows = [r for r in settled if r.get("bookkeeping") == "batch_match_spend"]
    assert len(rows) == 2 and len({r["task_id"] for r in rows}) == 2
    assert all(r["parent_task_id"] == "trigger" for r in rows)
    assert sum(r["usd"] for r in rows) == pytest.approx(0.004)
    assert sum(r["llm_calls"] for r in rows) == pytest.approx(2)
    assert world.calls.count("match_batch") == 2


def test_windows_pid_liveness_uses_non_signaling_openprocess(monkeypatch):
    """On Windows os.kill(pid, 0) is a signal, not a probe: liveness must use OpenProcess/GetExitCodeProcess."""
    import ctypes
    import types

    from eval import shape_eval
    calls = []

    def open_process(access, inherit, pid):
        calls.append(("open", access, inherit, pid))
        return 77

    def get_exit_code(handle, ref):
        calls.append(("exit", handle))
        ref._obj.value = 259  # STILL_ACTIVE
        return 1

    def close_handle(handle):
        calls.append(("close", handle))
        return 1

    kernel32 = types.SimpleNamespace(OpenProcess=open_process, GetExitCodeProcess=get_exit_code,
                                     CloseHandle=close_handle)
    monkeypatch.setattr(ctypes, "windll", types.SimpleNamespace(kernel32=kernel32), raising=False)
    monkeypatch.setattr(shape_eval.sys, "platform", "win32")

    def forbidden_kill(pid, sig):
        raise AssertionError(f"os.kill({pid}, {sig}) would signal the process on Windows")

    monkeypatch.setattr(shape_eval.os, "kill", forbidden_kill)
    assert shape_eval._pid_alive(123) is True
    assert ("open", 0x1000, False, 123) in calls
    assert ("exit", 77) in calls and ("close", 77) in calls


def test_resume_recovers_journal_only_dead_batch_as_idempotent_bookkeeping(tmp_path):
    """A crash after the paid journal write but before any task row still produces exactly one spend row."""
    from eval import shape_eval
    out = tmp_path / "rows.jsonl"
    shape_eval.append_batch_journal(out, {
        "record_type": "batch_match_call", "batch_id": "batch-orphan", "call": 0, "site": "a.com",
        "usd": 0.002, "llm_calls": 1, "latency_s": 0.2, "n": 1, "by": 0, "pid": 99999999,
        "task_ids": ["orphan"],
        "task_meta": [{"id": "orphan", "base_id": "orphan", "kind": "value", "site": "a.com",
                       "variant": "original"}],
        "by_task_meta": {"id": "orphan", "base_id": "orphan", "kind": "value", "site": "a.com",
                         "variant": "original"},
        "phase": "A", "model": "fake"})
    got = shape_eval.reconcile_provisional_rows(out)
    assert len(got) == 1
    row = got[0]
    assert row["bookkeeping"] == "batch_match_spend" and row["parent_task_id"] == "orphan"
    assert row["settlement_key"] == "batch-orphan:0:batch_match_spend"
    assert row["usd"] == pytest.approx(0.002) and row["llm_calls"] == pytest.approx(1)
    assert row["correct"] is None and row["settled"] is True
    again = shape_eval.reconcile_provisional_rows(out)
    assert [r["settlement_key"] for r in again] == ["batch-orphan:0:batch_match_spend"]


def test_journal_only_live_batch_is_not_recovered_early(monkeypatch):
    from eval import shape_eval
    rec = {"record_type": "batch_match_call", "batch_id": "live-orphan", "call": 0, "pid": 2222, "usd": 0.002}
    monkeypatch.setattr(shape_eval.os, "getpid", lambda: 1111)
    monkeypatch.setattr(shape_eval, "_pid_alive", lambda pid: True)
    rows, changed = shape_eval._reconcile_rows([], [rec])
    assert rows == [] and changed is False


def test_results_tolerate_and_repair_a_torn_trailing_line(tmp_path):
    from eval import shape_eval
    out = tmp_path / "rows.jsonl"
    first = {"phase": "A", "task_id": "complete", "usd": 0.1}
    second = {"phase": "A", "task_id": "next", "usd": 0.2}
    out.write_text(json.dumps(first) + "\n" + '{"phase": "A", "task_id": "torn"', encoding="utf-8")
    assert shape_eval.read_rows(out) == [first]
    shape_eval.append_row(out, second)
    text = out.read_text(encoding="utf-8")
    assert text.endswith("\n") and [json.loads(line) for line in text.splitlines()] == [first, second]


def test_append_preserves_a_complete_but_unterminated_final_row(tmp_path):
    from eval import shape_eval
    out = tmp_path / "rows.jsonl"
    first = {"phase": "A", "task_id": "complete", "usd": 0.1}
    second = {"phase": "A", "task_id": "next", "usd": 0.2}
    out.write_text(json.dumps(first), encoding="utf-8")  # the JSON payload survived; only its newline was torn off
    shape_eval.append_row(out, second)
    assert [json.loads(line) for line in out.read_text(encoding="utf-8").splitlines()] == [first, second]


def test_batch_journal_tolerates_and_repairs_a_torn_trailing_line(tmp_path):
    from eval import shape_eval
    out = tmp_path / "rows.jsonl"
    journal = shape_eval.batch_journal_path(out)
    first = {"record_type": "batch_match_call", "batch_id": "b", "call": 0, "usd": 0.001}
    second = {"record_type": "batch_match_call", "batch_id": "b", "call": 1, "usd": 0.002}
    journal.write_text(json.dumps(first) + "\n" + '{"record_type": "batch_match_call", "call":', encoding="utf-8")
    assert [r["call"] for r in shape_eval._read_batch_journal_unlocked(out)] == [0]
    shape_eval.append_batch_journal(out, second)
    rows = [json.loads(line) for line in journal.read_text(encoding="utf-8").splitlines()]
    assert [r["call"] for r in rows] == [0, 1] and rows[1]["usd"] == pytest.approx(0.002)


def test_live_provisional_rows_are_in_flight_and_not_restarted(monkeypatch):
    """A second runner must skip another live runner's provisional row, not treat it as done or redo it."""
    from eval import shape_eval
    row = {"phase": "A", "task_id": "running", "provisional": True, "settled": False,
           "batch_id": "live-batch", "batch_pid": 2222}
    monkeypatch.setattr(shape_eval.os, "getpid", lambda: 1111)
    monkeypatch.setattr(shape_eval, "_pid_alive", lambda pid: True)
    key = ("A", "running")
    skip = shape_eval.done_keys([row]) | shape_eval.in_flight_keys([row])
    assert key not in shape_eval.done_keys([row]) and key in shape_eval.in_flight_keys([row])
    assert key in skip
    monkeypatch.setattr(shape_eval, "_pid_alive", lambda pid: False)
    assert key not in shape_eval.in_flight_keys([row])


def test_windows_lock_retry_loop_uses_nonblocking_lk_nblck(tmp_path, monkeypatch):
    import errno
    import os
    import sys
    import types

    from eval import shape_eval
    path = tmp_path / "rows.jsonl.lock"
    fd = os.open(path, os.O_CREAT | os.O_RDWR)
    modes = []

    def locking(lock_fd, mode, nbytes):
        modes.append(mode)
        if len(modes) == 1:
            raise OSError(errno.EACCES, "locked")

    fake_msvcrt = types.SimpleNamespace(LK_LOCK=1, LK_NBLCK=2, locking=locking)
    monkeypatch.setitem(sys.modules, "msvcrt", fake_msvcrt)
    monkeypatch.setattr(shape_eval.os, "name", "nt")
    try:
        shape_eval._lock_fd(fd, path, timeout=1.0)
    finally:
        os.close(fd)
    assert modes == [fake_msvcrt.LK_NBLCK, fake_msvcrt.LK_NBLCK]


# --- 2. speculative overlap ---------------------------------------------------------------------------------------

def test_spec_guess_needs_every_example_value_in_the_task():
    hit, p = sg.spec_guess("How much does 'sharp  objects' cost in the shop?", SHAPES)
    assert hit["key"] == "k1" and p == {"title": "sharp  objects"}  # the task's own spelling
    assert sg.spec_guess("How much does 'Soumission' cost?", SHAPES) == (None, {})  # new value: no guess


def test_spec_run_is_used_when_the_matcher_agrees(world, monkeypatch):
    monkeypatch.setenv("ATLAS_SPEC", "1")
    monkeypatch.setenv("ATLAS_INTENT", "0")  # spec is the mechanism under test; intent is tested in test_drift
    world.seed()
    k1 = next(s["key"] for s in store.shapes_for(SITE) if s["shape"].startswith("price"))
    world.match = {"key": k1, "params": {"title": "Sharp Objects"}}
    got = sg.solve_script(world.task("What does the book 'Sharp Objects' cost in the shop?"), "fake", reuse=True)
    assert got["reuse"] == "shape" and got["answer"] == "£47.82"
    assert got["spec"] == {"run": k1, "run_used": True}
    assert len(world.runs) == 1 and world.calls == ["match", "verify"]


def test_spec_run_is_thrown_away_when_the_matcher_disagrees(world, monkeypatch):
    """The matcher, not the guess, decides: a different slot value means the script runs again with the matcher's."""
    monkeypatch.setenv("ATLAS_SPEC", "1")
    monkeypatch.setenv("ATLAS_INTENT", "0")  # spec is the mechanism under test; intent is tested in test_drift
    world.seed()
    k1 = next(s["key"] for s in store.shapes_for(SITE) if s["shape"].startswith("price"))
    world.match = {"key": k1, "params": {"title": "Tipping the Velvet"}}
    got = sg.solve_script(world.task("What does the book 'Tipping the Velvet' cost, now that 'Sharp Objects' is sold out?"), "fake",
                          reuse=True)
    assert got["answer"] == "£53.74" and got["spec"]["run_used"] is False
    # the discarded guess either ran first or was cancelled before it started; the matcher's value runs last
    assert [t for _, t in world.runs] in (["Sharp Objects", "Tipping the Velvet"], ["Tipping the Velvet"])


def test_spec_run_wasted_when_matcher_misses_then_write(world, monkeypatch):
    monkeypatch.setenv("ATLAS_SPEC", "1")
    world.seed()
    world.match = {"key": ""}
    got = sg.solve_script(world.task("How much is the book 'Sharp Objects' in the shop?"), "fake", reuse=True)
    assert got["spec"]["run_used"] is False and got["reuse"] is None and got["verified"]
    assert world.calls == ["match", "write", "verify"] and len(world.runs) == 2


def test_spec_write_used_when_the_matcher_misses(world, monkeypatch):
    monkeypatch.setenv("ATLAS_SPEC", "1")
    monkeypatch.setenv("ATLAS_SPEC_WRITE", "1")
    world.seed()
    world.match = {"key": ""}
    got = sg.solve_script(world.task("Which category is 'Soumission' in?"), "fake", reuse=True)
    assert got["spec"] == {"write": True, "write_used": True} and got["verified"]
    assert sorted(world.calls) == ["match", "verify", "write"] and got["llm_calls"] == 3


def test_spec_write_is_charged_when_the_shape_wins(world, monkeypatch):
    monkeypatch.setenv("ATLAS_SPEC", "1")
    monkeypatch.setenv("ATLAS_SPEC_WRITE", "1")
    world.seed()
    k1 = next(s["key"] for s in store.shapes_for(SITE) if s["shape"].startswith("price"))
    world.match = {"key": k1, "params": {"title": "Soumission"}}
    world.write_delay = {1: 0.3}
    got = sg.solve_script(world.task("Soumission: how much?"), "fake", reuse=True)
    assert got["reuse"] == "shape" and got["spec"]["write_used"] is False
    sg.wait_background()
    assert got["wasted_usd"] == pytest.approx(0.0128) and got["usd"] == pytest.approx(0.001 + 0.005 + 0.0128)


# --- 3. parallel candidate writes ---------------------------------------------------------------------------------

def _bad_for_writer_1(world):
    """Writer 1's script runs with a wrong value (a fixed slot, not in the task): the fake page has no answer."""
    world.write_title = lambda wid: "Sharp Objects" if wid == 2 else "Wrong Book"


def test_parallel_writes_accept_the_first_verified_candidate(world, monkeypatch):
    monkeypatch.setenv("ATLAS_WRITES_PARALLEL", "2")
    _bad_for_writer_1(world)
    world.write_delay = {2: 0.2}  # writer 1 lands first, fails the verifier; writer 2 is used without a repair
    got = sg.solve_script(world.task(EX), "fake", reuse=True)
    assert got["verified"] and got["answer"] == "£47.82" and got["shots"] == 2
    assert world.calls.count("write1") == 1 and world.calls.count("write2") == 1 and "write" not in world.calls
    assert got["parallel_writes"] == 2 and "write_wait" in got["timing_s"]


def test_parallel_writes_charge_the_ignored_candidate(world, monkeypatch):
    monkeypatch.setenv("ATLAS_WRITES_PARALLEL", "2")
    world.write_delay = {2: 0.4}  # writer 1 passes; writer 2 is still in flight and is ignored
    got = sg.solve_script(world.task(EX), "fake", reuse=True)
    assert got["verified"] and got["shots"] == 1
    sg.wait_background()
    assert got["wasted_usd"] == pytest.approx(0.0128) and got["llm_calls"] == 3


def test_parallel_writes_fall_back_to_a_repair(world, monkeypatch):
    """Both candidates fail: the third write (cap unchanged) is a normal repair with the last observation."""
    monkeypatch.setenv("ATLAS_WRITES_PARALLEL", "2")
    world.write_title = lambda wid: "Wrong Book"
    got = sg.solve_script(world.task(EX), "fake", reuse=True)
    assert not got["verified"] and got["answer"] is None and got["shots"] == 3
    assert sorted(world.calls) == ["write", "write1", "write2"] and "not found" in got["errors"][-1]


def test_parallel_wrong_candidate_is_never_accepted(world, monkeypatch):
    """The verifier still gates every candidate: a fast wrong one that the verifier fails is not returned."""
    monkeypatch.setenv("ATLAS_WRITES_PARALLEL", "2")
    world.write_title = lambda wid: "Soumission" if wid == 1 else "Sharp Objects"
    world.verdict = lambda ans: "pass" if ans == "£47.82" else "fail"
    world.write_delay = {2: 0.2}
    got = sg.solve_script(world.task(EX + " (not 'Soumission')"), "fake", reuse=True)
    assert got["answer"] == "£47.82" and got["shots"] == 2


def test_defaults_are_sequential(world):
    _bad_for_writer_1(world)
    got = sg.solve_script(world.task(EX), "fake", reuse=True)
    assert "parallel_writes" not in got and world.calls[0] == "write" and not sg.BACKGROUND


# --- 4. batch verify (offline design only) ------------------------------------------------------------------------

def test_verify_batch_never_passes_a_mixed_up_or_missing_entry(monkeypatch):
    runs = [({"task": "Price of 'Sharp Objects'?"}, {"answer": "£47.82", "final_url": "u", "final_text": "Sharp £47.82"}),
            ({"task": "Price of 'Soumission'?"}, {"answer": "£50.10", "final_url": "u", "final_text": "Soumission £50.10"}),
            ({"task": "Price of 'Velvet'?"}, {"answer": "£53.74", "final_url": "u", "final_text": "Velvet £53.74"}),
            ({"task": "UPC of 'Velvet'?"}, {"answer": "abc", "final_url": "u", "final_text": "Velvet abc"})]
    seen = []

    def call(model, system, user, **kw):
        seen.append(user)
        return r({"runs": [{"run": 1, "verdict": "pass", "answer_span": "£47.82"},
                           {"run": 2, "verdict": "pass", "answer_span": "£47.82"},   # span from run 1: refused
                           {"run": 3, "verdict": "fail", "answer_span": "", "next": "x"}]})  # run 4 missing
    monkeypatch.setattr(sg.llm, "call", call)
    got = sg.verify_batch(runs, "fake")
    assert len(seen) == 1 and "=== Run 4 ===" in seen[0]
    assert [g["verdict"] for g in got] == ["pass", "fail", "fail", "fail"]
    assert got[1]["retry_alone"] and got[3]["retry_alone"] and "retry_alone" not in got[2]


def test_claude_cli_error_envelope_raises(monkeypatch, tmp_path):
    import json
    import subprocess

    import pytest

    from atlas import llm
    monkeypatch.setattr(llm, "CLAUDE_LEDGER", tmp_path / "led.json")
    monkeypatch.setattr(llm, "LEDGER", tmp_path / "openai-led.json")
    import shutil
    monkeypatch.setattr(shutil, "which", lambda name: "/usr/bin/claude")

    monkeypatch.setattr(llm, "_auth_ok", [{"authMethod": "oauth_token", "_checked_epoch": llm.time.time()}])

    def install_popen(result, status):
        env = {"type": "result", "result": result, "is_error": True, "api_error_status": status, "total_cost_usd": 0}

        class ErrorPopen:
            def __init__(self, cmd, **kw):
                self.returncode = 0

            def communicate(self, input=None, timeout=None):
                return json.dumps(env), ""

            def kill(self):
                pass

        monkeypatch.setattr(subprocess, "Popen", ErrorPopen)

    install_popen("You've hit your 5-hour limit", 429)
    with pytest.raises(llm.BudgetExceeded):
        llm.claude_call("claude-sonnet", "sys", "hi")
    install_popen("invalid x-api-key", 401)
    with pytest.raises(RuntimeError):
        llm.claude_call("claude-sonnet", "sys", "hi")


def _cli(monkeypatch, tmp_path, stream, auth=None):
    import json
    import shutil
    import subprocess

    from atlas import llm
    monkeypatch.setattr(llm, "CLAUDE_LEDGER", tmp_path / "led.json")
    monkeypatch.setattr(llm, "LEDGER", tmp_path / "openai-led.json")  # _lock's lock file; never ~/.cu-optimisation
    monkeypatch.setattr(llm, "_auth_ok", [])
    monkeypatch.setattr(llm, "_overhead", {"s": 0.0})
    monkeypatch.setattr(shutil, "which", lambda name: "/usr/bin/claude")
    monkeypatch.setenv("ANTHROPIC_API_KEY", "test-not-a-key")
    monkeypatch.setenv("ANTHROPIC_AUTH_TOKEN", "test-not-a-token")
    seen = []
    auth = auth or {"loggedIn": True, "authMethod": "oauth_token", "apiProvider": "firstParty"}

    def run(cmd, **kw):
        seen.append((cmd, kw.get("env")))
        out = json.dumps(auth) if cmd[1:3] == ["auth", "status"] else "\n".join(json.dumps(e) for e in stream)
        return subprocess.CompletedProcess(cmd, 0, stdout=out, stderr="")
    monkeypatch.setattr(subprocess, "run", run)

    class CliPopen:
        def __init__(self, cmd, **kw):
            self.cmd = cmd
            self.returncode = 0
            seen.append((cmd, kw.get("env")))

        def communicate(self, input=None, timeout=None):
            return "\n".join(json.dumps(e) for e in stream), ""

        def kill(self):
            self.returncode = -9

    monkeypatch.setattr(subprocess, "Popen", CliPopen)
    return llm, seen


STREAM = [
    {"type": "system", "subtype": "init", "apiKeySource": "none", "model": "claude-sonnet-5-5"},
    {"type": "rate_limit_event", "rate_limit_info": {"unifiedWindows": {"five_hour": {"utilization": 0.1},
                                                                         "seven_day": {"utilization": 0.5}}}},
    {"type": "result", "is_error": False, "result": '{"a": 1}', "total_cost_usd": 0.01, "duration_ms": 1200,
     "duration_api_ms": 1000, "modelUsage": {"claude-sonnet-5-5": {}}},
]


def test_claude_call_drops_api_credentials_and_pins_model(monkeypatch, tmp_path):
    import json
    llm, seen = _cli(monkeypatch, tmp_path, STREAM)
    r = llm.claude_call("claude-sonnet", "sys", "hi")
    assert r["json"] == {"a": 1} and r["model_used"] == ["claude-sonnet-5-5"] and r["duration_api_ms"] == 1000
    assert len(seen) == 2  # auth status, then the call
    for cmd, env in seen:
        assert env is not None and "ANTHROPIC_API_KEY" not in env and "ANTHROPIC_AUTH_TOKEN" not in env
    call = seen[1][0]
    assert call[call.index("--model") + 1] == "claude-sonnet-5-5"
    log = json.loads(llm.CLAUDE_LEDGER.read_text())["log"][0]
    assert log["model_used"] == ["claude-sonnet-5-5"] and log["api_key_source"] == "none"
    assert log["duration_ms"] == 1200 and log["utilization"] == {"five_hour": 0.1, "seven_day": 0.5}
    assert llm.claude_overhead_s() == log["cli_overhead_s"] >= 0


def test_claude_call_refuses_api_key_login(monkeypatch, tmp_path):
    import pytest
    llm, seen = _cli(monkeypatch, tmp_path, STREAM, auth={"loggedIn": True, "authMethod": "api_key",
                                                          "apiProvider": "firstParty"})
    with pytest.raises(llm.NotSubscription):
        llm.claude_call("claude-sonnet", "sys", "hi")
    assert len(seen) == 1  # no model call was made


def test_claude_call_refuses_when_cli_reports_an_api_key(monkeypatch, tmp_path):
    import pytest
    stream = [{**STREAM[0], "apiKeySource": "ANTHROPIC_API_KEY"}, STREAM[2]]
    llm, _ = _cli(monkeypatch, tmp_path, stream)
    with pytest.raises(llm.NotSubscription):
        llm.claude_call("claude-sonnet", "sys", "hi")


def test_claude_call_caps_and_utilization_stop(monkeypatch, tmp_path):
    import pytest
    hot = [STREAM[0], {"type": "rate_limit_event", "rate_limit_info": {"unifiedWindows": {
        "five_hour": {"utilization": 0.95}}}}, STREAM[2]]
    llm, _ = _cli(monkeypatch, tmp_path, hot)
    assert llm.claude_call("claude-sonnet", "sys", "hi")["json"] == {"a": 1}  # this reply is kept
    with pytest.raises(llm.BudgetExceeded):  # the next call is refused before it runs
        llm.claude_call("claude-sonnet", "sys", "hi")
    llm, _ = _cli(monkeypatch, tmp_path / "b", STREAM)
    monkeypatch.setattr(llm, "CLAUDE_MAX_CALLS", 1)
    llm.claude_call("claude-sonnet", "sys", "hi")
    with pytest.raises(llm.BudgetExceeded):
        llm.claude_call("claude-sonnet", "sys", "hi")


def test_claude_call_fails_closed_without_api_key_source(monkeypatch, tmp_path):
    import json

    import pytest
    for init in ({k: v for k, v in STREAM[0].items() if k != "apiKeySource"}, {**STREAM[0], "apiKeySource": None}):
        llm, _ = _cli(monkeypatch, tmp_path, [init, STREAM[2]])
        with pytest.raises(llm.NotSubscription):
            llm.claude_call("claude-sonnet", "sys", "hi")
        led = json.loads((tmp_path / "led.json").read_text())  # no subscription call is settled
        assert led.get("usd", 0.0) == 0.0 and led.get("calls", 0) == 0 and not led.get("log")
        assert all(r.get("status") == "unreconciled" for r in led.get("reservations", {}).values())
    llm, _ = _cli(monkeypatch, tmp_path, [STREAM[2]])  # no init event at all
    with pytest.raises(llm.NotSubscription):
        llm.claude_call("claude-sonnet", "sys", "hi")


def test_ledger_lock_creates_missing_folder_and_releases_on_failure(monkeypatch, tmp_path):
    import os
    import threading

    import pytest

    from atlas import llm
    monkeypatch.setattr(llm, "LEDGER", tmp_path / "fresh" / "dir" / "led.json")
    with llm._lock:
        assert (tmp_path / "fresh" / "dir" / "led.json.lock").exists()
    assert not (tmp_path / "fresh" / "dir" / "led.json.lock").exists()

    def boom(*a, **k):
        raise PermissionError("no")
    monkeypatch.setattr(os, "open", boom)
    with pytest.raises(PermissionError):
        with llm._lock:
            pass
    monkeypatch.undo()
    got = []  # the thread lock is reentrant, so check from another thread that it was released
    th = threading.Thread(target=lambda: got.append(llm._Lock._t.acquire(timeout=2) and llm._Lock._t.release() is None))
    th.start()
    th.join()
    assert got == [True]


def test_claude_ledger_atomic_and_fails_closed_when_unreadable(monkeypatch, tmp_path):
    import json

    import pytest
    llm, _ = _cli(monkeypatch, tmp_path, STREAM)
    assert llm.claude_spent() == 0.0 and llm.claude_calls() == 0  # no ledger yet
    llm.claude_call("claude-sonnet", "sys", "hi")
    assert json.loads(llm.CLAUDE_LEDGER.read_text())["calls"] == 1 and not (tmp_path / "led.tmp").exists()
    llm.CLAUDE_LEDGER.write_text('{"usd": 0.0, "ca')  # torn / corrupt file
    with pytest.raises(llm.BudgetExceeded):
        llm.claude_call("claude-sonnet", "sys", "hi")


def test_claude_call_process_init_failure_retries_once_and_releases_nothing_extra(monkeypatch, tmp_path):
    import json
    import subprocess

    llm, _seen = _cli(monkeypatch, tmp_path, STREAM)
    monkeypatch.setattr(llm.time, "sleep", lambda _s: None)
    calls = []

    class FlakyPopen:
        def __init__(self, cmd, **kw):
            calls.append(cmd)
            self.returncode = 3221225794 if len(calls) == 1 else 0

        def communicate(self, input=None, timeout=None):
            if self.returncode:
                return "", ""
            return "\n".join(json.dumps(e) for e in STREAM), ""

        def kill(self):
            pass

    monkeypatch.setattr(subprocess, "Popen", FlakyPopen)
    out = llm.claude_call("claude-sonnet", "sys", "hi", timeout=30)
    assert out["json"] == {"a": 1}
    assert len(calls) == 2
    ledger = json.loads(llm.CLAUDE_LEDGER.read_text())
    assert len(ledger["log"]) == 1 and not ledger.get("unreconciled")


def test_claude_call_process_init_failure_exhausted_is_infra_and_unreserved(monkeypatch, tmp_path):
    import json
    import subprocess

    import pytest

    llm, _seen = _cli(monkeypatch, tmp_path, STREAM)
    monkeypatch.setattr(llm.time, "sleep", lambda _s: None)
    calls = []

    class FailingPopen:
        def __init__(self, cmd, **kw):
            calls.append(cmd)
            self.returncode = 3221225794

        def communicate(self, input=None, timeout=None):
            return "", ""

        def kill(self):
            pass

    monkeypatch.setattr(subprocess, "Popen", FailingPopen)
    with pytest.raises(llm.ProviderUnavailable) as exc:
        llm.claude_call("claude-sonnet", "sys", "hi", timeout=30)
    assert len(calls) == 2
    assert exc.value.attempts == 0 and exc.value.usd_reserved == 0.0
    assert not llm.CLAUDE_LEDGER.exists() or not json.loads(llm.CLAUDE_LEDGER.read_text()).get("reservations")
