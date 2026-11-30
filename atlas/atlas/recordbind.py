"""Record-bound evidence: bind every answer value to ONE record of a page or JSON body Atlas captured itself.

Legacy grounding (contract.validate_*_grounding) asks "is each value somewhere on a page the run saw?". That
cannot tell Alice's price from Bob's on a shared listing, a sidebar value from the record's own, or page 1's name
from page 2's price. This module answers "do all values of one answer record come from one record container,
and is that the record of the step's entity?" using only harness-owned evidence:

* DOM record snapshots that rt.run_in_browser takes itself (RECORD_SNAPSHOT_JS) after script calls and after
  the script returns. Document ids are issued per main-frame navigation; record ids are element indices inside
  one snapshot. The script never calls the recorder and no helper's return contract changed.
* Same-site network_json bodies captured by the runtime's response listener (response index + JSON path).

Outcomes (``bind_answer``):

* ``mode="legacy"`` - record binding could not run for the WHOLE answer (no snapshot, a value that does not
  resolve in any captured record space, any truncation, nested values, a computation, budget exhaustion).
  Callers then use the unchanged legacy result: never weaker than base.
* ``mode="record", ok=True`` - every value resolved, and each answer record binds inside one container of one
  snapshot (or one JSON object), including the entity identity when the step has an identity slot.
* ``mode="record", ok=False`` - every value resolved, but no consistent record binding exists: a hard reject.

Record containers (DOM). An element is a *parallel item* when its parent has another child with the same
signature (tag + sorted classes) and a similar child structure (table rows, cards, list items, KV rows). Two
values are *split* across records when, under their lowest common ancestor, they sit in two parallel siblings
at DIFFERENT relative slots while each sibling also has the other's slot (a listing row has its own value for
both fields) - unless the other sibling's matching slot reads like a label for the field (a KV line
"Joined 2020"). Values in parallel siblings at the SAME relative slot are KV rows of one record. When the
values' common ancestor is not inside a parallel item (page level), a value inside a parallel item X requires
every other value to be inside X, in a KV sibling of X at the same slot, or to be a page heading (h1/h2)
outside any parallel item.

Identity (``identity_slots``). Only the step's entity slot is identity: a slot role "identity", or (without
roles) a slot NAME that names an entity (name/title/person/user/product/item/book/id/sku/...) and nothing that
names a filter, label, panel, sort key, category, date or amount. The identity value must occur as a whole
token (case-insensitive text; digit strings exact, so "123" never matches "00123" or "1234") inside the bound
record, or - for a detail page - in an h1/h2 heading, the document title or a URL path segment, provided no
sibling record of the bound one carries the identity (the listing has the entity's own row, so the answer must
come from it). A query string is never identity.
"""
from __future__ import annotations

import re
from bisect import bisect_right
from typing import Any
from urllib.parse import unquote, urlsplit

from . import contract

MODE_RECORD = "record"
MODE_LEGACY = "legacy"
MAX_CANDIDATES = 400  # occurrences of one value in one snapshot; more is ambiguous -> legacy
MAX_SEARCH_STEPS = 50000  # binding search budget per answer; exhausting it -> legacy, never a reject
MAX_UNITS = 100
MAX_FIELDS = 12
MAX_JSON_SCALARS = 20000
EVIDENCE_MAX_UNITS = 30
EVIDENCE_MAX_CHARS = 4000
CONTAINER_EXCERPT_CHARS = 300
FIELD_EXCERPT_CHARS = 120

_FLAG_HIDDEN, _FLAG_H1, _FLAG_H2, _FLAG_HN = 1, 2, 4, 8
_ROOT_TAGS = {"body", "html", "main"}
_PAGE = -2  # pseudo node: document title / URL path identity

_IDENTITY_WORDS = frozenset("""
name title person people user username author employee member customer client product item book movie film
show sku isbn id code slug company org organisation organization repo repository package player team artist
album song course student patient account ticket issue record entity profile listing hotel restaurant
""".split())
_NON_IDENTITY_WORDS = frozenset("""
filter filters sort order by tab panel section category categories tag tags type kind label query q search
keyword keywords term terms page status color colour size date month year day time lang language country region
city currency unit field column attribute metric option mode view format limit count min max threshold price
amount group genre department level stage step menu link button
""".split())


def _name_tokens(name: str) -> list[str]:
    spaced = re.sub(r"([a-z0-9])([A-Z])", r"\1 \2", str(name or ""))
    return [t for t in re.split(r"[^A-Za-z0-9]+", spaced.casefold()) if t]


def identity_slots(params: dict | None, slot_roles: dict | None = None) -> dict[str, str]:
    """{slot: value} of the step's entity slots. Conservative: unknown names are never identity."""
    out: dict[str, str] = {}
    for key, value in (params or {}).items():
        if not isinstance(key, str) or key.startswith("__atlas"):
            continue
        if isinstance(value, bool) or not isinstance(value, (str, int)):
            continue
        text = " ".join(str(value).split())
        if not text or len(text) > 200:
            continue
        role = (slot_roles or {}).get(key) if isinstance(slot_roles, dict) else None
        if isinstance(role, str) and role.strip():
            if role.strip().casefold() in ("identity", "entity"):
                out[key] = text
            continue
        tokens = _name_tokens(key)
        if tokens and any(t in _IDENTITY_WORDS for t in tokens) and not any(t in _NON_IDENTITY_WORDS for t in tokens):
            out[key] = text
    return out


def _collapse(value: Any) -> str:
    return " ".join(str(value or "").split())


def _edge_ok(text: str, start: int, end: int) -> bool:
    """Whole-token boundaries: no letter/digit run continues the match, and no decimal/thousands tail."""
    if start > 0:
        prev = text[start - 1]
        if prev.isalnum() and text[start].isalnum():
            return False
        if prev in ".," and text[start].isdigit() and start > 1 and text[start - 2].isdigit():
            return False
    if end < len(text):
        nxt = text[end]
        if nxt.isalnum() and text[end - 1].isalnum():
            return False
        if nxt in ".," and text[end - 1].isdigit() and end + 1 < len(text) and text[end + 1].isdigit():
            return False
    return True


def _token_spans(text: str, needle: str, casefold: bool = False, limit: int = MAX_CANDIDATES + 1,
                 folded: str | None = None) -> list:
    if not needle:
        return []
    hay, pin = text, needle
    if casefold:
        hay = folded if folded is not None else text.casefold()
        pin = needle.casefold()
        if len(hay) != len(text) or len(pin) != len(needle):
            hay, pin = text.lower(), needle.lower()  # casefold changed lengths (e.g. 'ß'): length-safe lower()
            if len(hay) != len(text) or len(pin) != len(needle):
                hay, pin = text, needle
    out, start = [], 0
    while len(out) < limit:
        i = hay.find(pin, start)
        if i < 0:
            break
        if _edge_ok(text, i, i + len(pin)):
            out.append((i, i + len(pin)))
        start = i + 1
    return out


class _Snap:
    """One harness-owned DOM snapshot with tree helpers. Raises ValueError when malformed."""

    def __init__(self, raw: dict):
        if not isinstance(raw, dict):
            raise ValueError("snapshot is not an object")
        self.id = str(raw.get("id") or "")
        self.doc = str(raw.get("doc") or "")
        self.url = str(raw.get("url") or "")
        self.title = _collapse(raw.get("title"))
        self.text = str(raw.get("text") or "")
        sigs = raw.get("sigs")
        nodes = raw.get("nodes")
        if not self.id or not isinstance(sigs, list) or not isinstance(nodes, list) or not nodes:
            raise ValueError("snapshot is missing ids, signatures or nodes")
        n = len(nodes)
        self.parent, self.sig, self.start, self.end, self.flags = [], [], [], [], []
        self.children: list[list[int]] = [[] for _ in range(n)]
        self.depth = [0] * n
        tlen = len(self.text)
        for i, node in enumerate(nodes):
            if not isinstance(node, list) or len(node) != 5 or not all(isinstance(x, int) and not isinstance(x, bool)
                                                                       for x in node):
                raise ValueError("malformed snapshot node")
            p, s, a, b, f = node
            if not (-1 <= p < i) or (p == -1) != (i == 0) or not (0 <= s < len(sigs)) or not (0 <= a <= b <= tlen):
                raise ValueError("snapshot node out of range")
            if p >= 0:
                if not (self.start[p] <= a and b <= self.end[p]):
                    raise ValueError("snapshot node outside its parent")
                self.children[p].append(i)
                self.depth[i] = self.depth[p] + 1
            self.parent.append(p)
            self.sig.append(str(sigs[s]))
            self.start.append(a)
            self.end.append(b)
            self.flags.append(f)
        self.attrs: list[tuple[int, str, str]] = []
        for item in raw.get("attrs") or []:
            if isinstance(item, list) and len(item) == 3 and isinstance(item[0], int) and 0 <= item[0] < n:
                self.attrs.append((item[0], str(item[1]), _collapse(item[2])))
        self.ctl: list[tuple[int, bool]] = []
        for item in raw.get("ctl") or []:
            if isinstance(item, list) and len(item) == 2 and isinstance(item[0], int) and 0 <= item[0] < n:
                self.ctl.append((item[0], bool(item[1])))
        self._numeric = None
        self._markers: dict[int, list[str]] | None = None
        self._marker_tokens: dict[int, frozenset] = {}
        self.marker_nodes: dict[tuple, set[int]] = {}
        self.marker_cache: dict[str, tuple[list[int], list[int]]] = {}
        self._folded = None
        self._child_starts: dict[int, list[int]] = {}
        self._parallel: dict[int, bool] = {}
        self._in_parallel: dict[int, bool] = {}
        self._rel: dict[tuple[int, int], tuple] = {}

    def tag(self, i: int) -> str:
        return self.sig[i].split(".", 1)[0]

    def node_text(self, i: int) -> str:
        return self.text[self.start[i]:self.end[i]].strip()

    @property
    def folded(self) -> str:
        if self._folded is None:
            self._folded = self.text.casefold()
        return self._folded

    def deepest(self, a: int, b: int) -> int:
        """The deepest element whose subtree text covers [a, b). Sibling ranges are disjoint and ordered."""
        cur = 0
        while True:
            kids = self.children[cur]
            if not kids:
                return cur
            starts = self._child_starts.get(cur)
            if starts is None:
                starts = self._child_starts[cur] = [self.start[c] for c in kids]
            pos = bisect_right(starts, a) - 1
            nxt = None
            while pos >= 0 and nxt is None:
                c = kids[pos]
                if self.start[c] <= a and b <= self.end[c] and self.start[c] < self.end[c]:
                    nxt = c
                elif self.end[c] > self.start[c]:
                    break  # a non-empty earlier sibling that does not cover [a, b): no child covers it
                pos -= 1
            if nxt is None:
                return cur
            cur = nxt

    def ancestors(self, i: int):
        while i >= 0:
            yield i
            i = self.parent[i]

    def inside(self, node: int, container: int) -> bool:
        return any(a == container for a in self.ancestors(node))

    def lca(self, nodes: list[int]) -> int:
        cur = nodes[0]
        for other in nodes[1:]:
            a, b = cur, other
            while self.depth[a] > self.depth[b]:
                a = self.parent[a]
            while self.depth[b] > self.depth[a]:
                b = self.parent[b]
            while a != b:
                a, b = self.parent[a], self.parent[b]
            cur = a
        return cur

    def child_toward(self, ancestor: int, node: int) -> int | None:
        prev = None
        for a in self.ancestors(node):
            if a == ancestor:
                return prev
            prev = a
        return None

    def _child_tags(self, i: int) -> frozenset:
        return frozenset(self.tag(c) for c in self.children[i])

    def similar(self, x: int, y: int) -> bool:
        """Same tag, a shared class (state classes such as `is-winner`, `odd`/`even` or `active` differ per row)
        or both classless, and a similar child structure (by child tag)."""
        tx, *cx = self.sig[x].split(".")
        ty, *cy = self.sig[y].split(".")
        if tx != ty or (bool(cx) != bool(cy)) or (cx and not set(cx) & set(cy)):
            return False
        fx, fy = self._child_tags(x), self._child_tags(y)
        if not fx and not fy:
            return True
        return bool(fx | fy) and len(fx & fy) / len(fx | fy) >= 0.5

    def parallel(self, i: int) -> bool:
        """A repeated item: a same-signature, structurally similar sibling exists."""
        if i in self._parallel:
            return self._parallel[i]
        p = self.parent[i]
        ok = (p >= 0 and self.tag(i) not in _ROOT_TAGS
              and any(c != i and self.similar(i, c) for c in self.children[p]))
        self._parallel[i] = ok
        return ok

    def in_parallel(self, i: int) -> bool:
        if i not in self._in_parallel:
            self._in_parallel[i] = any(self.parallel(a) for a in self.ancestors(i))
        return self._in_parallel[i]

    def highest_parallel_below(self, top: int, node: int) -> int | None:
        best = None
        for a in self.ancestors(node):
            if a == top:
                break
            if self.parallel(a):
                best = a
        return best

    def rel(self, top: int, node: int) -> tuple:
        """Relative slot path from top (exclusive) to node: (tag, nth same-tag sibling) steps. Tags, not
        signatures: a per-row state class on a cell must not move the cell's slot."""
        key = (top, node)
        if key not in self._rel:
            steps = []
            for a in self.ancestors(node):
                if a == top:
                    break
                p = self.parent[a]
                same = [c for c in self.children[p] if self.tag(c) == self.tag(a)]
                steps.append((self.tag(a), same.index(a)))
            self._rel[key] = tuple(reversed(steps))
        return self._rel[key]

    def follow(self, top: int, path: tuple, partial: bool = False) -> int | None:
        """The node at a relative slot path. partial=True returns the deepest existing step instead (an empty
        badge cell is still the row's badge slot) unless not even the first step exists."""
        cur = top
        for depth, (tag, nth) in enumerate(path):
            same = [c for c in self.children[cur] if self.tag(c) == tag]
            if nth >= len(same):
                return cur if partial and depth > 0 else None
            cur = same[nth]
        return cur

    def markers(self, i: int) -> frozenset:
        """Folded name tokens of an element's non-text markers: classes, data-*/aria-current/role, SVG icon
        title/use reference, and aria-label/title/alt."""
        if self._markers is None:
            self._markers = {}
            for idx, name, value in self.attrs:
                if name in ("marker", "aria-label", "title", "alt"):
                    self._markers.setdefault(idx, []).append(value)
        if i not in self._marker_tokens:
            classes = self.sig[i].split(".")[1:]
            raw = " ".join(classes + self._markers.get(i, []))
            self._marker_tokens[i] = frozenset(_name_tokens(raw))
        return self._marker_tokens[i]

    def heading(self, i: int) -> bool:
        return bool(self.flags[i] & (_FLAG_H1 | _FLAG_H2))

    def numeric_tokens(self):
        if self._numeric is None:
            self._numeric = list(contract._iter_numeric_tokens(self.text))
        return self._numeric


def _label_like(text: str, key: str) -> bool:
    """Short text naming the field: a KV label such as 'Price:' for key 'price'."""
    text = _collapse(text)
    if not text or len(text) > 40:
        return False
    key_tokens = {t for t in _name_tokens(key) if len(t) > 1}
    text_tokens = set(re.findall(r"[a-z0-9]+", text.casefold()))
    return bool(key_tokens & text_tokens)


# --- value resolution ----------------------------------------------------------------------------------------

def _value_kind(value: Any, declared: str | None) -> str | None:
    if isinstance(value, bool):
        return "boolean"
    if isinstance(value, (int, float)):
        return "number" if declared in ("number", "integer") else "string"
    if isinstance(value, str):
        if not value.strip():
            return None
        return "number" if declared in ("number", "integer") else "string"
    return None


_BOOL_TOKENS = {True: ("yes", "true"), False: ("no", "false")}


_MARKER_STOP = frozenset("is has have the of a an icon icons flag status state marker bool fa fas far svg".split())
_MARKER_NEGATION = frozenset("no not non none out off false without un never".split())


def _marker_nodes(snap: _Snap, key: str) -> tuple[list[int], list[int]]:
    """(positive, negated) elements whose markers name the field: class `winner`/`is-winner`, data-winner,
    an icon titled 'Winner'; `out-of-stock`/`not-winner` are the field's negated markers."""
    cached = snap.marker_cache.get(key)
    if cached is not None:
        return cached
    want = {t for t in _name_tokens(key) if len(t) >= 3 and t not in _MARKER_STOP}
    pos, neg = [], []
    if want:
        for i in range(len(snap.parent)):
            tokens = snap.markers(i)
            if want <= tokens:
                (neg if tokens & _MARKER_NEGATION else pos).append(i)
    snap.marker_cache[key] = (pos, neg)
    return pos, neg


def _marker_row(snap: _Snap, node: int) -> int | None:
    """The record row of a marker: its nearest repeated ancestor-or-self that carries text (not an icon cell)."""
    return next((a for a in snap.ancestors(node) if snap.parallel(a) and snap.node_text(a)), None)


def _dom_candidates(snap: _Snap, value: Any, kind: str, key: str = "") -> list[int] | None:
    """Element indices carrying the value; None when ambiguous beyond the candidate cap."""
    found: list[int] = []
    seen: set[int] = set()

    def add(i: int) -> bool:
        if i not in seen:
            seen.add(i)
            found.append(i)
        return len(found) <= MAX_CANDIDATES

    if kind == "boolean":
        for idx, state in snap.ctl:
            if state is value and not add(idx):
                return None
        for token in _BOOL_TOKENS[value]:
            for a, b in _token_spans(snap.text, token, casefold=True, folded=snap.folded):
                if not add(snap.deepest(a, b)):
                    return None
        pos, neg = _marker_nodes(snap, key) if key else ([], [])
        marked = set(pos if value else neg)
        if not value and pos:
            # A row whose siblings carry the field's marker and which carries none itself: false by absence.
            rows = {r for r in (_marker_row(snap, n) for n in pos) if r is not None}
            for row in rows:
                parent = snap.parent[row]
                for sib in snap.children[parent] if parent >= 0 else []:
                    if sib not in rows and snap.similar(sib, row) and not any(snap.inside(n, sib) for n in pos):
                        marked.add(sib)
        for idx in sorted(marked):
            if not add(idx):
                return None
        snap.marker_nodes[(key, value)] = marked
        return found
    if kind == "number":
        claim = contract._parse_numeric_value(value)
        if claim is None:
            kind = "string"
        else:
            for got, a, b in snap.numeric_tokens():
                if got.value == claim.value and contract._currency_compatible(claim.currency, got.currency):
                    if not add(snap.deepest(a, b)):
                        return None
            return found
    text = _collapse(value)
    for a, b in _token_spans(snap.text, text):
        if not add(snap.deepest(a, b)):
            return None
    url_key = contract._resolved_url_key(text, snap.url) if contract._url_like(text) else None
    for idx, name, attr_value in snap.attrs:
        if name == "href":
            if url_key is not None and contract._resolved_url_keys_match(
                    url_key, contract._resolved_url_key(attr_value, snap.url)):
                if not add(idx):
                    return None
        elif attr_value == text and not add(idx):
            return None
    return found


def _identity_dom(snap: _Snap, value: str) -> tuple[list[int], bool]:
    """(elements whose text/attributes carry the identity as a whole token, page-level identity)."""
    found: list[int] = []
    seen: set[int] = set()
    for a, b in _token_spans(snap.text, value, casefold=True, limit=MAX_CANDIDATES, folded=snap.folded):
        i = snap.deepest(a, b)
        if i not in seen:
            seen.add(i)
            found.append(i)
    for idx, name, attr_value in snap.attrs:
        hay = attr_value
        if name == "href":
            try:
                hay = unquote(urlsplit(attr_value).path)
            except ValueError:
                continue
        if idx not in seen and _token_spans(hay, value, casefold=True, limit=1):
            seen.add(idx)
            found.append(idx)
    page = bool(_token_spans(snap.title, value, casefold=True, limit=1))
    if not page:
        try:
            path = unquote(urlsplit(snap.url).path)
        except ValueError:
            path = ""
        variants = {value, "-".join(value.split()), "_".join(value.split())}
        page = any(_token_spans(path, v, casefold=True, limit=1) for v in variants)
    return found[:MAX_CANDIDATES], page


class _Budget:
    def __init__(self, steps: int = MAX_SEARCH_STEPS):
        self.left = steps

    def spend(self, n: int = 1) -> bool:
        self.left -= n
        return self.left >= 0


class _BudgetExhausted(Exception):
    pass


def _split(snap: _Snap, a: int, ka: str, b: int, kb: str) -> bool:
    """Values a and b sit in two different parallel records (see module docstring)."""
    if a == b or snap.inside(a, b) or snap.inside(b, a):
        return False
    top = snap.lca([a, b])
    A, B = snap.child_toward(top, a), snap.child_toward(top, b)
    if A is None or B is None or not snap.similar(A, B):
        return False
    ra, rb = snap.rel(A, a), snap.rel(B, b)
    if ra == rb:
        return False  # the same slot in sibling rows: one field per row (KV rows)
    a_in_b, b_in_a = snap.follow(B, ra, partial=True), snap.follow(A, rb, partial=True)
    if a_in_b is None or b_in_a is None:
        return False  # the siblings do not both have a slot for both fields (different structures)
    if _label_like(snap.node_text(a_in_b), kb) or _label_like(snap.node_text(b_in_a), ka):
        return False  # KV lines: the other row's slot is the label of this field
    return True


def _structure_ok(snap: _Snap, items: list[tuple[str, int, str]], idents: list[int]) -> bool:
    """items: (field key, element, role) with role 'field' | 'identity' | 'page' (page-level identity)."""
    elems = [(k, n, r) for k, n, r in items if n >= 0]
    for x in range(len(elems)):
        for y in range(x + 1, len(elems)):
            if _split(snap, elems[x][1], elems[x][0], elems[y][1], elems[y][0]):
                return False
    page_identity = any(r == "page" for _k, _n, r in items)
    if len(elems) <= 1 and not page_identity:
        return True
    nodes = [n for _k, n, _r in elems]
    top = snap.lca(nodes) if nodes else 0
    in_record = any(snap.parallel(a) for a in snap.ancestors(top))

    def page_heading(k: str, n: int, r: str) -> bool:
        return r in ("field", "identity") and snap.heading(n) and not snap.in_parallel(n)

    def guard(rows: list[int]) -> bool:
        """No sibling record of the bound rows carries the identity (the entity has its own row there)."""
        for row in rows:
            p = snap.parent[row]
            if p < 0:
                continue
            for i in idents:
                sib = snap.child_toward(p, i)
                if sib is not None and sib != row and snap.similar(sib, row):
                    return False
        return True

    rows_of_fields = []
    for k, f, r in elems:
        if r == "field":
            row = snap.highest_parallel_below(-1, f)
            if row is not None:
                rows_of_fields.append(row)
    if page_identity and not guard(rows_of_fields):
        return False
    if in_record:
        return True
    for k, f, r in elems:
        X = snap.highest_parallel_below(top, f)
        if X is None:
            continue
        for k2, g, r2 in elems:
            if g == f or snap.inside(g, X):
                continue
            Y = snap.child_toward(snap.parent[X], g)
            if Y is not None and Y != X and snap.similar(Y, X) and not _split(snap, f, k, g, k2):
                continue  # KV rows of one record (same slot, or the other row's slot is this field's label)
            if page_heading(k2, g, r2):
                if r2 == "identity" and not guard(rows_of_fields):
                    return False
                continue
            return False
    return True


def _bind_unit_dom(snap: _Snap, cands: list[tuple[str, list[int]]], idents: list[tuple[str, list[int], bool]],
                   budget: _Budget) -> list[tuple[str, int]] | None:
    """A consistent assignment of one element per field (plus identity), or None."""
    order = sorted(cands, key=lambda kc: len(kc[1]))
    chosen: list[tuple[str, int]] = []

    def identity_ok() -> bool:
        items = [(k, n, "field") for k, n in chosen]
        for key, nodes, page in idents:
            if not nodes and not page:
                continue  # absent from this snapshot: unproven here, never a mismatch
            options = [(n, "identity") for n in nodes] + ([(_PAGE, "page")] if page else [])
            ok = False
            for n, role in options:
                if not budget.spend():
                    raise _BudgetExhausted
                if _structure_ok(snap, items + [(key, n, role)], nodes):
                    ok = True
                    break
            if not ok:
                return False
        return True

    def dfs(depth: int) -> bool:
        if depth == len(order):
            if not budget.spend():
                raise _BudgetExhausted
            if not _structure_ok(snap, [(k, n, "field") for k, n in chosen], []):
                return False
            return identity_ok() if idents else True
        key, nodes = order[depth]
        for n in nodes:
            if not budget.spend():
                raise _BudgetExhausted
            if any(_split(snap, n, key, m, k) for k, m in chosen):
                continue
            chosen.append((key, n))
            if dfs(depth + 1):
                return True
            chosen.pop()
        return False

    return list(chosen) if dfs(0) else None


# --- JSON space ----------------------------------------------------------------------------------------------

def _json_rows(res: dict, allowed_url: str | None) -> tuple[list[tuple[int, str, list]], bool]:
    """[(response index, url, [(path tuple, scalar)])], complete?"""
    entries = res.get("network_json")
    if not isinstance(entries, list) or not entries:
        return [], True
    complete = not res.get("network_json_truncated")
    out = []
    for ri, entry in enumerate(entries):
        if not isinstance(entry, dict):
            continue
        if entry.get("truncated") or "json" not in entry:
            complete = False
            continue
        url = str(entry.get("url") or "")
        if allowed_url and not contract._same_site_url(url, allowed_url):
            continue
        scalars: list = []
        stack = [((), entry["json"])]
        while stack:
            path, value = stack.pop()
            if len(scalars) >= MAX_JSON_SCALARS or len(path) > 24:
                complete = False
                break
            if isinstance(value, dict):
                stack.extend((path + (str(k),), v) for k, v in reversed(list(value.items())))
            elif isinstance(value, list):
                stack.extend((path + (i,), v) for i, v in reversed(list(enumerate(value))))
            elif isinstance(value, (str, int, float, bool)):
                scalars.append((path, value))
        out.append((ri, url, scalars))
    return out, complete


def _json_match(scalar: Any, value: Any, kind: str, base_url: str) -> bool:
    if kind == "boolean":
        return isinstance(scalar, bool) and scalar is value
    if isinstance(scalar, bool):
        return False
    if kind == "number":
        claim = contract._parse_numeric_value(value)
        got = contract._parse_numeric_value(scalar)
        if claim is not None and got is not None:
            return claim.value == got.value and contract._currency_compatible(claim.currency, got.currency)
    text, got_text = _collapse(value), _collapse(scalar)
    if text == got_text:
        return True
    if isinstance(scalar, str) and contract._url_like(text) and contract._url_like(got_text):
        return contract._resolved_url_keys_match(contract._resolved_url_key(text, base_url),
                                                 contract._resolved_url_key(got_text, base_url))
    return False


def _json_identity_present(scalars: list, identity: dict[str, str]) -> bool:
    return any((isinstance(s, str) and _token_spans(_collapse(s), value, casefold=True, limit=1))
               or (isinstance(s, int) and not isinstance(s, bool) and str(s) == value)
               for value in identity.values() for _p, s in scalars)


def _json_split(p: tuple, q: tuple) -> bool:
    for x, y in zip(p, q):
        if x != y:
            return isinstance(x, int) and isinstance(y, int)
    return False


def _json_record_prefix(paths: list[tuple]) -> tuple:
    """Common prefix of the field paths, cut after its last array index (the record element)."""
    common = paths[0]
    for p in paths[1:]:
        n = 0
        while n < min(len(common), len(p)) and common[n] == p[n]:
            n += 1
        common = common[:n]
    last = max((i for i, t in enumerate(common) if isinstance(t, int)), default=-1)
    return common[:last + 1]


def _bind_unit_json(scalars: list, unit: list[tuple[str, Any, str]], idents: dict[str, str], base_url: str,
                    budget: _Budget) -> list[tuple[str, tuple]] | None | bool:
    """Assignment of JSON paths, None when values resolve but cannot bind, False when a value is absent."""
    cands = []
    for key, value, kind in unit:
        paths = [p for p, s in scalars if _json_match(s, value, kind, base_url)]
        if not paths:
            return False
        if len(paths) > MAX_CANDIDATES:
            raise _BudgetExhausted
        cands.append((key, paths))
    ident_cands = []
    for key, value in idents.items():
        paths = [p for p, s in scalars
                 if (isinstance(s, str) and _token_spans(_collapse(s), value, casefold=True, limit=1))
                 or (isinstance(s, int) and not isinstance(s, bool) and str(s) == value)]
        ident_cands.append((key, paths))
    order = sorted(cands, key=lambda kc: len(kc[1]))
    chosen: list[tuple[str, tuple]] = []

    def dfs(depth: int) -> bool:
        if depth == len(order):
            prefix = _json_record_prefix([p for _k, p in chosen])
            for _key, paths in ident_cands:
                if paths and not any(p[:len(prefix)] == prefix and not any(_json_split(p, c) for _k, c in chosen)
                           for p in paths):
                    return False
            return True
        key, paths = order[depth]
        for p in paths:
            if not budget.spend():
                raise _BudgetExhausted
            if any(_json_split(p, c) for _k, c in chosen):
                continue
            chosen.append((key, p))
            if dfs(depth + 1):
                return True
            chosen.pop()
        return False

    return list(chosen) if dfs(0) else None


# --- whole answer ----------------------------------------------------------------------------------------------

def _units(answer: Any, schema: dict | None) -> tuple[list[list[tuple[str, Any, str]]], str | None]:
    types = contract.schema_field_types(schema)
    if isinstance(answer, list):
        rows = answer
    elif isinstance(answer, dict):
        rows = [answer]
    else:
        rows = [{"answer": answer}]
    if len(rows) > MAX_UNITS:
        return [], "more answer records than the binding bound"
    units = []
    for row in rows:
        if not isinstance(row, dict) or not row or len(row) > MAX_FIELDS:
            return [], "an answer record is not a bounded object"
        unit = []
        for key, value in row.items():
            if value is None:
                continue
            if isinstance(value, (dict, list, tuple)):
                return [], f"field {key!r} is a nested value"
            kind = _value_kind(value, types.get(str(key)))
            if kind is None:
                if isinstance(value, str):
                    continue  # empty strings carry no evidence either way
                return [], f"field {key!r} has an unsupported type"
            unit.append((str(key), value, kind))
        if not unit:
            return [], "an answer record has no value to bind"
        units.append(unit)
    return units, None


def _excerpt(text: str, limit: int) -> str:
    text = _collapse(text)
    return text if len(text) <= limit else text[:limit - 1] + "…"


def _legacy(reason: str, identity: dict) -> dict:
    return {"mode": MODE_LEGACY, "ok": True, "coverage": "partial", "reason": reason,
            "identity": sorted(identity), "identity_bound": False, "records": []}


def bind_answer(res: dict, schema: dict | None = None, identity: dict[str, str] | None = None) -> dict:
    """Record-bound resolution of res['answer'] (see module docstring). Never raises."""
    identity = dict(identity or {})
    try:
        return _bind_answer(res, schema, identity)
    except _BudgetExhausted:
        return _legacy("record binding search budget exhausted", identity)
    except Exception as e:  # noqa: BLE001 - evidence code must fail to legacy, never break grounding
        return _legacy(f"record binding unavailable: {type(e).__name__}", identity)


def _bind_answer(res: dict, schema: dict | None, identity: dict[str, str]) -> dict:
    if res.get("computation") is not None:
        return _legacy("deterministic computation answers are grounded by their evidence quotes", identity)
    units, why = _units(res.get("answer"), schema)
    if why:
        return _legacy(why, identity)
    if res.get("record_snapshots_truncated"):
        return _legacy("a record snapshot was truncated or a document state was not captured", identity)
    snaps = []
    for raw in res.get("record_snapshots") or []:
        try:
            snap = _Snap(raw)
        except ValueError as e:
            return _legacy(f"malformed record snapshot: {e}", identity)
        if raw.get("truncated"):
            return _legacy(f"record snapshot {snap.id} was truncated", identity)
        snaps.append(snap)
    json_rows, json_complete = _json_rows(res, res.get("final_url"))
    if not snaps and not json_rows:
        return _legacy("no harness-owned record snapshot", identity)
    if not json_complete:
        return _legacy("captured network JSON was truncated", identity)
    budget = _Budget()
    ident_dom = {s.id: [(k, *_identity_dom(s, v)) for k, v in identity.items()] for s in snaps}
    bound: list[dict] = []
    resolved_all = True
    unproven_units = 0
    first_reject = None
    for ui, unit in enumerate(units):
        unit_bound = None
        dom_seen = [False] * len(unit)
        dom_cands = []
        for snap in snaps:
            cands = []
            for vi, (key, value, kind) in enumerate(unit):
                nodes = _dom_candidates(snap, value, kind, key)
                if nodes is None:
                    raise _BudgetExhausted
                dom_seen[vi] = dom_seen[vi] or bool(nodes)
                cands.append((key, nodes))
            if all(nodes for _key, nodes in cands):
                dom_cands.append((snap, cands))
        json_seen = [any(_json_match(sc, value, kind, url) for _ri, url, scalars in json_rows for _p, sc in scalars)
                     for _key, value, kind in unit]
        # A unit is resolved when every value is found in the DOM snapshots, or every value in the JSON bodies
        # (possibly in different documents/responses: that is exactly the cross-record mix binding refuses).
        unit_resolved = all(dom_seen) or all(json_seen)
        unit_mismatch = False
        unit_proven = False
        if all(dom_seen):
            # Identity present in a snapshot where the unit resolves: the unit must bind to it there.
            present = [(snap, cands) for snap, cands in dom_cands
                       if any(nodes or page for _k, nodes, page in ident_dom[snap.id])]
            for snap, cands in (present if identity and present else dom_cands):
                got = _bind_unit_dom(snap, cands, ident_dom[snap.id], budget)
                if got is not None:
                    unit_bound = ("dom", snap, got)
                    unit_proven = all(nodes or page for _k, nodes, page in ident_dom[snap.id])
                    break
            unit_mismatch = unit_bound is None and bool(identity and present)
        if unit_bound is None and all(json_seen):
            present_json = [row for row in json_rows if _json_identity_present(row[2], identity)]
            for ri, url, scalars in (present_json if identity and present_json else json_rows):
                got = _bind_unit_json(scalars, unit, identity, url, budget)
                if got:
                    unit_bound = ("json", (ri, url), got)
                    unit_proven = all(_json_identity_present(scalars, {k: v}) for k, v in identity.items())
                    unit_mismatch = False
                    break
            else:
                unit_mismatch = unit_mismatch or bool(identity and present_json)
        if unit_bound is not None and not unit_proven:
            unproven_units += 1
        if not unit_resolved:
            resolved_all = False
            break
        if unit_bound is None and first_reject is None:
            keys = ", ".join(k for k, _v, _kind in unit)
            first_reject = (f"record {ui} values ({keys})" if isinstance(res.get("answer"), list)
                            else f"answer values ({keys})" if isinstance(res.get("answer"), dict)
                            else "the answer value") + (
                (" does not" if not isinstance(res.get("answer"), (list, dict)) else " do not")
                + (" come from the record of the step's identity "
                   + ", ".join(repr(v) for v in identity.values())
                   + " (the identity is on the captured page, bound to a different record)" if unit_mismatch
                   else " come from one record of one captured page"))
        if unit_bound is not None:
            bound.append(_unit_evidence(ui, unit, unit_bound))
    if not resolved_all:
        return _legacy("an answer value does not resolve in any harness-captured record", identity)
    out = {"mode": MODE_RECORD, "ok": first_reject is None, "coverage": "complete",
           "reason": first_reject or "", "identity": sorted(identity), "_identity_map": dict(identity),
           "identity_bound": bool(identity) and first_reject is None and unproven_units == 0,
           "identity_unproven_records": unproven_units, "records": bound[:EVIDENCE_MAX_UNITS],
           "_all_records": bound,
           "records_omitted": max(0, len(bound) - EVIDENCE_MAX_UNITS)}
    return out


def quote_keeps_binding(res: dict, answer: Any, schema: dict | None = None) -> bool:
    """A verifier quote may replace a record-bound field only if the answer still binds in record mode."""
    binding = res.get("record_binding") or {}
    if binding.get("mode") != MODE_RECORD or not binding.get("ok"):
        return True  # legacy answers keep the unchanged legacy quote rules
    trial = bind_answer({**res, "answer": answer}, schema, binding.get("_identity_map") or {})
    return trial.get("mode") == MODE_RECORD and bool(trial.get("ok"))


def _unit_evidence(ui: int, unit: list, unit_bound: tuple) -> dict:
    space, where, assignment = unit_bound
    if space == "json":
        ri, url = where
        paths = [p for _k, p in assignment]
        prefix = _json_record_prefix(paths) if paths else ()
        return {"unit": ui, "space": "json", "document": f"response {ri}", "url": url,
                "record_id": f"json{ri}:" + "/".join(str(t) for t in prefix),
                "fields": {k: "/".join(str(t) for t in p) for k, p in assignment}}
    snap = where
    nodes = [n for _k, n in assignment]
    top = snap.lca(nodes)
    container = next((a for a in snap.ancestors(top) if snap.parallel(a)), top)
    values = {k: v for k, v, _kind in unit}
    markers = {}
    for k, n in assignment:
        v = values.get(k)
        if isinstance(v, bool) and n in snap.marker_nodes.get((k, v), set()):
            tokens = " ".join(sorted(snap.markers(n))) or "(no marker on this row)"
            markers[k] = {"value": v, "marker": _excerpt(f"<{snap.sig[n]}> {tokens}", FIELD_EXCERPT_CHARS)}
    out = {"unit": ui, "space": "dom", "document": snap.doc, "snapshot": snap.id, "url": snap.url,
           "record_id": f"{snap.id}#{container}",
           "container": _excerpt(snap.node_text(container), CONTAINER_EXCERPT_CHARS),
           "fields": {k: _excerpt(snap.node_text(n), FIELD_EXCERPT_CHARS) for k, n in assignment}}
    if markers:
        out["markers"] = markers
        row_text = _excerpt(snap.node_text(container), 2000)
        out["_controls"] = [{"checked": m["value"], "label": f"{k.replace('_', ' ')} {row_text}",
                             "source": "atlas record marker"} for k, m in markers.items()]
    return out


def marker_controls(binding: dict | None) -> list[dict]:
    """Harness-derived control states for boolean fields bound to a non-text marker of their own record."""
    if not isinstance(binding, dict) or binding.get("mode") != MODE_RECORD or not binding.get("ok"):
        return []
    return [c for item in binding.get("_all_records") or [] for c in item.get("_controls") or []]


SNAPSHOT_MAX_NODES = 20000
RECORD_MAX_ATTR = 1000
SNAPSHOT_MAX_CHARS = 1000000
_STATIC_SKIP = {"script", "style", "noscript", "template", "head", "iframe", "object"}
_STATIC_INLINE = {"a", "abbr", "b", "bdi", "bdo", "cite", "code", "data", "dfn", "em", "font", "i", "kbd", "mark", "q",
                  "s", "samp", "small", "span", "strong", "sub", "sup", "time", "u", "var", "wbr", "label", "img",
                  "input", "button", "select", "option", "textarea"}


def snapshot_from_tree(root: Any, url: str, title: str = "", snap_id: str = "h0", doc: str = "h0") -> dict:
    """The same record snapshot as rt.RECORD_SNAPSHOT_JS, from a static HTML tree (compiled.Node) the harness
    fetched itself (HTTP replay). Static HTML has no script edits: control defaults are the served values."""
    from urllib.parse import urljoin

    body = next((n for n in _walk_static(root) if getattr(n, "tag", None) == "body"), root)
    out = {"id": snap_id, "doc": doc, "url": url, "title": _collapse(title), "nodes": [], "sigs": [], "attrs": [],
           "ctl": [], "truncated": False}
    sig_index: dict[str, int] = {}
    chunks: list[str] = []
    state = {"len": 0, "space": True}

    def add(text: str) -> None:
        text = re.sub(r"\s+", " ", text)
        if state["space"] and text.startswith(" "):
            text = text[1:]
        if text:
            chunks.append(text)
            state["len"] += len(text)
            state["space"] = text.endswith(" ")

    def boundary() -> None:
        if not state["space"]:
            chunks.append(" ")
            state["len"] += 1
            state["space"] = True

    def visit(node: Any, parent: int, hidden: bool) -> None:
        if out["truncated"] or node.tag in _STATIC_SKIP:
            return
        if len(out["nodes"]) >= SNAPSHOT_MAX_NODES or state["len"] > SNAPSHOT_MAX_CHARS:
            out["truncated"] = True
            return
        attrs = node.attrs or {}
        kind = (attrs.get("type") or "").lower()
        secret = (node.tag == "input" and kind in ("password", "hidden")) or "password" in (
            attrs.get("autocomplete") or "").lower()
        hidden = hidden or bool(getattr(node, "hidden", False))
        cls = ".".join(sorted((attrs.get("class") or "").split()))
        key = f"{node.tag}.{cls}" if cls else node.tag
        if key not in sig_index:
            sig_index[key] = len(out["sigs"])
            out["sigs"].append(key)
        idx = len(out["nodes"])
        flags = 1 if hidden else 0
        if node.tag == "h1" or (attrs.get("role") == "heading" and attrs.get("aria-level") == "1"):
            flags |= 2
        elif node.tag == "h2":
            flags |= 4
        elif node.tag in ("h3", "h4", "h5", "h6") or attrs.get("role") == "heading":
            flags |= 8
        entry = [parent, sig_index[key], 0, 0, flags]
        out["nodes"].append(entry)
        block = hidden or node.tag not in _STATIC_INLINE
        if block:
            boundary()
        entry[2] = state["len"]
        if not secret:
            if node.tag in ("a", "area") and "href" in attrs:
                out["attrs"].append([idx, "href", _collapse(urljoin(url, attrs["href"]))])
            for name in ("title", "aria-label", "alt", "datetime"):
                if _collapse(attrs.get(name)):
                    out["attrs"].append([idx, name, _collapse(attrs[name])])
            if node.tag == "input" and _collapse(attrs.get("value")):
                out["attrs"].append([idx, "value", _collapse(attrs["value"])])
                if kind in ("checkbox", "radio"):
                    out["ctl"].append([idx, 1 if "checked" in attrs else 0])
            for name in ("aria-checked", "aria-pressed", "aria-selected"):
                if (attrs.get(name) or "").lower() in ("true", "false"):
                    out["ctl"].append([idx, 1 if attrs[name].lower() == "true" else 0])
            marks = []
            for name, value in attrs.items():
                if name.startswith("data-") and len(name) <= 60:
                    marks += [name[5:], str(value or "")[:80]]
            for name in ("aria-current", "role"):
                if name in attrs:
                    marks += [name, str(attrs[name] or "")]
            if node.tag == "svg":
                for sub in _walk_static(node):
                    if sub.tag == "title":
                        marks.append(" ".join(k for k in sub.kids if isinstance(k, str)))
                    elif sub.tag == "use":
                        marks.append(sub.attrs.get("href") or sub.attrs.get("xlink:href") or "")
            if marks:
                out["attrs"].append([idx, "marker", _collapse(" ".join(marks))[:RECORD_MAX_ATTR]])
        if node.tag == "svg":  # an icon is one marker leaf
            entry[3] = state["len"]
            if block:
                boundary()
            return
        for kid in node.kids:
            if out["truncated"]:
                break
            if isinstance(kid, str):
                if not secret:
                    add(kid)
            elif kid.tag == "br":
                boundary()
            else:
                visit(kid, idx, hidden)
        entry[3] = state["len"]
        if block:
            boundary()

    if body is not None and getattr(body, "tag", None):
        visit(body, -1, False)
    out["text"] = "".join(chunks)
    return out


def _walk_static(node: Any):
    stack = [node]
    while stack:
        cur = stack.pop()
        if cur is None or isinstance(cur, str):
            continue
        yield cur
        stack.extend(reversed(getattr(cur, "kids", []) or []))


def snapshot_from_html(html: str, url: str, snap_id: str = "h0", doc: str = "h0") -> dict:
    from . import compiled

    root = compiled.parse(html or "")
    title = next((compiled.norm(compiled.text_of(n)) for n in compiled.walk(root) if n.tag == "title"), "")
    return snapshot_from_tree(root, url, title, snap_id=snap_id, doc=doc)


def evidence_text(binding: dict | None) -> str:
    """Bounded verifier block: bound record excerpts per field, with explicit coverage."""
    if not isinstance(binding, dict) or not binding.get("mode"):
        return ""
    if binding.get("mode") != MODE_RECORD:
        return (f"Record-bound evidence: coverage partial (legacy grounding only; {binding.get('reason', '')}). "
                "Atlas could not tie the answer values to one record of a page it captured itself.\n")
    names = ", ".join(binding.get("identity") or [])
    if binding.get("identity_bound"):
        ident = f"; identity {names} bound in-record"
    elif names:
        ident = (f"; identity {names} UNPROVEN: its value is not on the captured pages of the bound records, so "
                 "check that the answer belongs to the requested entity")
    else:
        ident = ""
    head = ("Record-bound evidence: coverage complete (Atlas resolved every answer value inside one record of a "
            "page it captured itself" + ident + "):\n")
    rows, used, cut = [], len(head), False
    for item in binding.get("records") or []:
        fields = "; ".join(f"{k}={v!r}" for k, v in (item.get("fields") or {}).items())
        for k, m in (item.get("markers") or {}).items():
            fields += f"; {k}={m.get('value')} from non-text marker {m.get('marker')!r}"
        row = (f"  record {item.get('unit')}: {item.get('space')} {item.get('document')} {item.get('url')} "
               f"id {item.get('record_id')}" + (f" container {item.get('container')!r}" if item.get("container")
                                                 else "") + f" fields {fields}")
        if used + len(row) > EVIDENCE_MAX_CHARS:
            cut = True
            break
        rows.append(row)
        used += len(row) + 1
    omitted = int(binding.get("records_omitted") or 0)
    if cut or omitted:
        rows.append("  (record excerpts truncated: coverage of the binding is complete, the excerpt list is partial)")
    return head + "\n".join(rows) + "\n"
