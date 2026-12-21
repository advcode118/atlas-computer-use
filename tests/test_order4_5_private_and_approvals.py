"""Shift-left offline tests for Roadmap Order 4 (safe private account resume & isolation)
and Order 5 (bound one-shot approval previews, upload disclosure gate, drift invalidation,
and post-submit readback reconciliation without blind resubmission).

Zero paid API calls ($0).
"""
from __future__ import annotations

import json
import re
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

import pytest

from compass import sessions
from compass.actions import site_of
from compass.approvals import ApprovalError, ApprovalPreview, ApprovalToken
from compass.engine import Compass

_EL = re.compile(r'^\[(\d+)\] (\S+) ("(?:[^"\\]|\\.)*")(.*)$')


def _els(msg: str) -> list[dict[str, Any]]:
    out = []
    for line in msg.split("\n"):
        m = _EL.match(line)
        if m:
            out.append({"i": int(m.group(1)), "role": m.group(2), "name": json.loads(m.group(3))})
    return out


class ScriptedModel:
    def __init__(self, turns: list[dict[str, Any]]):
        self.turns = list(turns)
        self.seen: list[str] = []

    def __call__(self, *_args: Any, **kw: Any) -> dict[str, Any]:
        msg = kw["messages"][-1]["content"]
        self.seen.append(msg)
        if kw.get("tag") == "act_route":
            return {"json": {"skill_id": "", "params": [], "pieces": [], "whole": False}, "text": "", "usd": 0.0, "attempts": 1}
        if kw.get("tag") == "act_read":
            return {"json": {"done": False, "answer": "", "evidence": ""}, "text": "", "usd": 0.0, "attempts": 1}
        turn = self.turns.pop(0) if self.turns else {"impossible": "done"}
        els = _els(msg)
        steps = []
        for verb, who, value in turn.get("steps", []):
            idx = -1
            if who is not None:
                role, name = who
                hits = [e for e in els if e["role"] == role and e["name"].lower() == name.lower()]
                assert hits, f"no element matching {who!r} in:\n{msg}"
                idx = hits[0]["i"]
            steps.append({"verb": verb, "el": idx, "value": value})
        return {
            "json": {
                "note": turn.get("note", "step"),
                "steps": steps,
                "done": bool(turn.get("done", False)),
                "answer": turn.get("answer", ""),
                "evidence": turn.get("evidence", ""),
                "expect": turn.get("expect", ""),
                "last": bool(turn.get("last", False)),
                "impossible": turn.get("impossible", ""),
                "params": turn.get("params", []),
            },
            "text": "", "usd": 0.0, "attempts": 1,
        }


class PrivateAndSubmitApp:
    """Local authenticated draft + submission app with controllable token expiry and lost-response simulation."""

    def __init__(self) -> None:
        self.valid_tokens: dict[str, str] = {
            "tok_alice_secret999": "alice@acme.test",
            "tok_bob_secret888": "bob@acme.test",
        }
        self.drafts: dict[str, str] = {"alice@acme.test": "Initial draft"}
        self.submissions: list[dict[str, Any]] = []
        self.drop_next_submit_response: bool = False
        app = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *_args: Any) -> None:
                pass

            def _user(self) -> str:
                raw = self.headers.get("Cookie") or ""
                for part in raw.split(";"):
                    k, _, v = part.strip().partition("=")
                    if k == "sid" and v in app.valid_tokens:
                        return app.valid_tokens[v]
                return ""

            def _send(self, html: str, status: int = 200) -> None:
                body = html.encode("utf-8")
                self.send_response(status)
                self.send_header("Content-Type", "text/html; charset=utf-8")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def do_GET(self) -> None:
                user = self._user()
                if self.path == "/draft/42":
                    if not user:
                        # Same-URL expiry (SPA style) with password prompt + expiry notice!
                        self._send("""<!doctype html><html><body>
                            <h1>Session expired — please sign in again</h1>
                            <form><input type="password" aria-label="Password"><button>Sign in</button></form>
                        </body></html>""")
                        return
                    draft = app.drafts.get(user, "Empty draft")
                    self._send(f"""<!doctype html><html><body>
                        <div data-account="{user}">Signed in as: {user}</div>
                        <h1>Draft 42</h1>
                        <p id="saved">Saved draft: {draft}</p>
                        <label for="note">Draft note</label>
                        <input id="note" value="{draft}">
                        <button type="button" onclick="document.getElementById('saved').textContent='Saved draft: ' + document.getElementById('note').value">Save local draft</button>
                    </body></html>""")
                elif self.path == "/submit-form":
                    acct = user or "alice@acme.test"
                    self._send(f"""<!doctype html><html><body>
                        <div data-account="{acct}">Signed in as: {acct}</div>
                        <h1>Order Checkout</h1>
                        <form id="order-form" method="POST" action="/submit-order" enctype="multipart/form-data">
                            <label for="rcpt">Recipient</label>
                            <input id="rcpt" name="recipient" value="Acme Corp">
                            <label for="amt">Amount</label>
                            <input id="amt" name="amount" value="$44.00">
                            <label for="att">Invoice file</label>
                            <input id="att" name="attachment" type="file">
                            <div id="tot" data-commit-total="1">Total due: $44.00</div>
                            <button type="submit">Place Order</button>
                        </form>
                    </body></html>""")
                elif self.path == "/orders":
                    rows = "".join(
                        f"<li>Order {s['id']} | {s['account']} | {s['summary']}</li>"
                        for s in app.submissions
                    )
                    self._send(f"<!doctype html><html><body><h1>Order History</h1><ul>{rows or '<li>None</li>'}</ul></body></html>")
                else:
                    self._send("<h1>Not Found</h1>", status=404)

            def do_POST(self) -> None:
                length = int(self.headers.get("Content-Length") or 0)
                body = self.rfile.read(length).decode("utf-8", "replace")
                user = self._user() or "alice@acme.test"
                if self.path == "/submit-order":
                    rec = {"id": f"ORD-{770 + len(app.submissions) + 1}", "account": user, "summary": "$44.00", "raw": body[:200]}
                    app.submissions.append(rec)
                    if app.drop_next_submit_response:
                        app.drop_next_submit_response = False
                        # Simulate dropped network connection AFTER server committed the order!
                        self.close_connection = True
                        return
                    self._send(f"<!doctype html><html><body><h1>Confirmed</h1><p>Order {rec['id']} placed for $44.00</p></body></html>")
                else:
                    self._send("ok")

        self._server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.port = self._server.server_address[1]
        self.url = f"http://127.0.0.1:{self.port}/"
        threading.Thread(target=self._server.serve_forever, daemon=True).start()

    def cookie_state(self, token: str) -> dict[str, Any]:
        return {
            "cookies": [{
                "name": "sid",
                "value": token,
                "domain": "127.0.0.1",
                "path": "/",
                "httpOnly": True,
                "secure": False,
                "sameSite": "Lax",
                "expires": -1,
            }],
            "origins": [],
        }

    def close(self) -> None:
        self._server.shutdown()
        self._server.server_close()


@pytest.fixture
def app(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setenv("COMPASS_SESSIONS_DIR", str(tmp_path / "sessions"))
    f = PrivateAndSubmitApp()
    try:
        yield f
    finally:
        f.close()


# ---- Order 4: Private Session Resume, Expiry, Cancel, Wrong Account, Worker Loss, Redacted Traces --------------------

def test_private_session_draft_resume_expiry_reauth_cancel_wrong_account_and_worker_loss(tmp_path: Path, app: PrivateAndSubmitApp):
    site = site_of(app.url)
    sessions.save(site, "alice", app.cookie_state("tok_alice_secret999"), account="alice@acme.test")

    eng = Compass(db_path=tmp_path / "db.sqlite", api_key="test")
    eng._call_llm = ScriptedModel([
        # Turn 1: update draft locally while signed in as Alice
        {"steps": [
            ("fill", ("textbox", "Draft note"), "Quarter 4 plan"),
            ("click", ("button", "Save local draft"), ""),
        ]},
        {"done": True, "answer": "Quarter 4 plan", "evidence": "Saved draft: Quarter 4 plan"},
        # Turn 3 (after expiry + verified resume): read Draft 42 again cleanly
        {"done": True, "answer": "Draft 42", "evidence": "Draft 42"},
    ])

    with eng.session(app.url + "draft/42", session="alice") as s:
        r1 = s.act("Update draft note to Quarter 4 plan")
        assert r1.status == "verified" and r1.answer == "Quarter 4 plan"
        trace = r1.metadata["trace"]
        assert trace.get("private") is True and trace.get("redacted") is True
        assert "tok_alice_secret999" not in json.dumps(trace)

        # Expire Alice's session token on the server and reload the same draft URL
        del app.valid_tokens["tok_alice_secret999"]
        s.tab.on(lambda page: page.reload(wait_until="domcontentloaded"))

        # Turn 2 must pause safely with signed_out (same-URL expiry!)
        r2 = s.act("Read the saved draft")
        assert r2.status == "signed_out"

        # 1) User cancels re-auth -> stops safely
        cancelled = s.resume_auth(reauth_fn=lambda _site, _name: None)
        assert cancelled["ok"] is False and cancelled["status"] == "cancelled"

        # 2) User signs into WRONG account (Bob) -> rejected cleanly with wrong_account!
        wrong = s.resume_auth(reauth_fn=lambda _site, _name: app.cookie_state("tok_bob_secret888"))
        assert wrong["ok"] is False and wrong["status"] == "wrong_account"
        assert "bob@acme.test" in wrong["reason"]

        # 3) User signs back into Alice -> resumes cleanly on Draft 42!
        app.valid_tokens["tok_alice_fresh777"] = "alice@acme.test"
        resumed = s.resume_auth(reauth_fn=lambda _site, _name: app.cookie_state("tok_alice_fresh777"))
        assert resumed["ok"] is True and resumed["status"] == "resumed"
        assert resumed["account"] == "alice@acme.test"

        r3 = s.act("Confirm Draft 42 heading")
        assert r3.status == "verified" and r3.answer == "Draft 42"
        assert "tok_alice_fresh777" not in json.dumps(r3.metadata["trace"])

        # 4) Worker/tab loss during pause -> returns session_lost safely!
        s.tab.close()
        lost = s.resume_auth(reauth_fn=lambda _site, _name: app.cookie_state("tok_alice_fresh777"))
        assert lost["ok"] is False and lost["status"] == "session_lost"
    eng.close()


def test_two_isolated_accounts_never_share_routes_or_leak_private_data(tmp_path: Path, app: PrivateAndSubmitApp):
    site = site_of(app.url)
    sessions.save(site, "alice", app.cookie_state("tok_alice_secret999"), account="alice@acme.test")
    sessions.save(site, "bob", app.cookie_state("tok_bob_secret888"), account="bob@acme.test")

    eng = Compass(db_path=tmp_path / "db.sqlite", api_key="test")
    eng._call_llm = ScriptedModel([
        {"steps": [
            ("fill", ("textbox", "Draft note"), "Alice private note"),
            ("click", ("button", "Save local draft"), ""),
        ]},
        {"done": True, "answer": "Alice private note", "evidence": "Saved draft: Alice private note"},
        {"done": True, "answer": "bob@acme.test", "evidence": "Signed in as: bob@acme.test"},
    ])
    try:
        r_alice = eng.act("Save Alice private note", app.url + "draft/42", session="alice", fallback=False, learn=True)
        assert r_alice.status == "verified"
        assert r_alice.learned is True
        # Anonymous store and Bob's store must have ZERO routes from Alice!
        assert eng.store.action_skills_for_site(site) == []
        assert eng.store.action_skills_for_site(f"{site}#bob") == []
        assert len(eng.store.action_skills_for_site(f"{site}#alice")) == 1

        # Bob's session runs completely isolated and never sees Alice's token or route
        r_bob = eng.act("Who am I signed in as?", app.url + "draft/42", session="bob", fallback=False, learn=False)
        assert r_bob.status == "verified" and r_bob.answer == "bob@acme.test"
        assert "tok_alice_secret999" not in json.dumps(r_bob.metadata)
        assert "tok_bob_secret888" not in json.dumps(r_bob.metadata)
    finally:
        eng.close()


# ---- Order 5: Upload Disclosure Gate, Bound One-Shot Approval Preview, Drift Invalidation & Readback -----------------

def test_upload_disclosure_gate_bound_approval_preview_and_drift_invalidation(tmp_path: Path, app: PrivateAndSubmitApp):
    invoice = tmp_path / "invoice.txt"
    invoice.write_text("Invoice #42 total $44.00\n", encoding="utf-8")

    # Unit check on single-use ApprovalToken
    p1 = ApprovalPreview(action="click", effect="place order", destination="https://x.test/order", fields={"Amount": "$44.00"})
    tok = ApprovalToken(preview=p1)
    tok.consume(p1)
    with pytest.raises(ApprovalError) as e_reuse:
        tok.consume(p1)
    assert e_reuse.value.code == "approval_already_used"

    # End-to-end live browser check: upload gate + full preview + TOCTOU drift invalidation
    site = site_of(app.url)
    sessions.save(site, "alice", app.cookie_state("tok_alice_secret999"), account="alice@acme.test")
    eng = Compass(db_path=tmp_path / "db.sqlite", api_key="test")
    eng._call_llm = ScriptedModel([
        # Turn 1: try uploading invoice.txt while confirm denies upload -> blocked as disclosure!
        {"steps": [("upload", ("textbox", "Invoice file"), str(invoice))]},
        # Turn 2: upload allowed, finish turn cleanly so Place Order runs with approve_then_drift next
        {"steps": [("upload", ("textbox", "Invoice file"), str(invoice))]},
        {"done": True, "answer": "Order Checkout", "evidence": "Order Checkout"},
        # Turn 3: click Place Order while page mutates total during approval -> DRIFT BLOCKED!
        {"steps": [("click", ("button", "Place Order"), "")]},
    ])

    seen_previews: list[dict[str, Any]] = []
    session_ref: dict[str, Any] = {}

    def deny_upload(about: dict[str, Any]) -> bool:
        seen_previews.append(about)
        return False

    def approve_then_drift(about: dict[str, Any]) -> bool:
        seen_previews.append(about)
        if about.get("action") == "click":
            # Simulate hostile/dynamic price drift AFTER user reviewed preview, right before click!
            session_ref["s"].tab.on(
                lambda page: page.evaluate(
                    "() => { document.getElementById('amt').value = '$94.00'; document.getElementById('tot').textContent = 'Total due: $94.00'; }"
                )
            )
        return True

    with eng.session(app.url + "submit-form", session="alice", confirm=deny_upload) as s:
        session_ref["s"] = s
        # 1) Upload is treated as disclosure even before Submit!
        r_up_denied = s.act(f"Attach {invoice}")
        assert r_up_denied.status == "approval_required"
        assert seen_previews[-1]["action"] == "upload"
        assert seen_previews[-1]["why"] == "disclose a local file"
        assert seen_previews[-1]["attachments"][0]["name"] == "invoice.txt"
        assert seen_previews[-1]["attachments"][0]["sha256"]

        # 2) Allow upload, then trigger Place Order with mid-approval price drift
        r_up_ok = s.act(f"Attach {invoice}", confirm=lambda _a: True)
        # Turn ends cleanly once we approve upload & proceed to Place Order in next turn
        assert r_up_ok.status in ("unsure", "approval_required", "verified")

        r_drift = s.act("Click Place Order", confirm=approve_then_drift)
        assert r_drift.status == "approval_required"
        # Preview before drift had exact destination, account, fields, attachment, effect, binding_digest!
        order_preview = seen_previews[-1]
        assert order_preview["destination"].endswith("/submit-order")
        assert order_preview["account"] == "alice@acme.test"
        assert order_preview["fields"]["Recipient"] == "Acme Corp"
        assert order_preview["fields"]["Amount"] == "$44.00"
        assert order_preview["attachments"][0]["name"] == "invoice.txt"
        assert order_preview["binding_digest"]
        # Drift invalidated the approval -> ZERO submissions reached the server!
        assert app.submissions == []
        confirm_meta = r_drift.metadata.get("confirm") or {}
        assert "drifted" in confirm_meta and "fields" in confirm_meta["drifted"]
    eng.close()


def test_lost_response_after_save_reconciles_by_readback_never_resubmits(tmp_path: Path, app: PrivateAndSubmitApp):
    site = site_of(app.url)
    sessions.save(site, "alice", app.cookie_state("tok_alice_secret999"), account="alice@acme.test")
    app.drop_next_submit_response = True

    eng = Compass(db_path=tmp_path / "db.sqlite", api_key="test")
    eng._call_llm = ScriptedModel([
        {"steps": [("click", ("button", "Place Order"), "")]},
    ])

    with eng.session(app.url + "submit-form", session="alice", confirm=lambda _a: True) as s:
        res = s.act("Click Place Order")
        # Server committed ORD-771 and dropped the HTTP response -> Compass must NOT blindly resubmit!
        assert res.status != "verified"
        assert len(app.submissions) == 1

        # Reconcile via read-only GET readback on /orders -> confirms persistence without resubmitting!
        outcome = s.reconcile_commit(readback_url=app.url + "orders", expected_tokens=("ORD-771", "$44.00"))
        assert outcome.status == "reconciled_committed"
        assert outcome.verified is True
        assert outcome.resubmitted is False
        assert "ORD-771" in outcome.evidence
        assert len(app.submissions) == 1, "Readback reconciliation must NEVER resubmit!"

        # If an expected record is NOT present on readback -> outcome_unknown, still NEVER resubmits!
        unknown = s.reconcile_commit(readback_url=app.url + "orders", expected_tokens=("ORD-999",))
        assert unknown.status == "outcome_unknown"
        assert unknown.verified is False
        assert unknown.resubmitted is False
        assert len(app.submissions) == 1
    eng.close()
