"""Copy a SQLite Atlas store into another store (normally the shared Postgres), with script source inlined.

  python -m atlas.migrate --to "$ATLAS_DB_URL"                 # from ATLAS_DB (default data/atlas.db)
  python -m atlas.migrate --from data/atlas_shape_eval.db --to postgresql://...
  python -m atlas.migrate --to ... --dry-run                   # counts only, writes nothing

Keyed tables (versions, active, scripts, shapes, task_index, compiled) are upserted, so a re-run updates rather than
duplicates. The full-text tables are replaced per copied site. events and runs are appended, skipping rows the target
already holds (exact match), so a re-run adds nothing twice. One transaction: a failure leaves the target unchanged."""
from __future__ import annotations

import argparse
import json
import sqlite3
from collections import Counter
import sys
from pathlib import Path

from . import store

KEYED = ("versions", "active", "scripts", "shapes", "task_index", "compiled")
APPEND = ("events", "runs")
FTS = ("action_fts", "page_fts")


def _dedupe_key(table: str, row: tuple) -> tuple:
    """Stable full-row identity across SQLite text and Postgres JSONB representations."""
    if table != "runs":
        return tuple(row)
    payload = row[3]
    try:
        obj = json.loads(payload) if isinstance(payload, str) else payload
        payload = json.dumps(obj, sort_keys=True, ensure_ascii=False)
    except (TypeError, ValueError):
        pass
    return (row[0], row[1], row[2], payload)


def _rows(src: sqlite3.Connection, table: str) -> list[tuple]:
    """All rows in the store's column order; columns or tables an older file lacks come back as NULL / no rows."""
    cols = store.COLS[table]
    have = {r[1] for r in src.execute(f"PRAGMA table_info({table})")}
    if not have:
        return []
    sel = ", ".join(c if c in have else "NULL" for c in cols)
    return src.execute(f"SELECT {sel} FROM {table}").fetchall()


def migrate(src_path: str | Path, target: str, dry_run: bool = False, log=print) -> dict:
    src = sqlite3.connect(f"file:{Path(src_path).resolve().as_posix()}?mode=ro", uri=True)  # never changes the source
    dst = None
    try:
        dst = None if dry_run else store.connect(target)
        missing_code = []
        data = {t: _rows(src, t) for t in KEYED + APPEND + FTS}
        for t in ("scripts", "shapes"):  # inline the source of every script still on this machine
            ip, ic = store.COLS[t].index("path"), store.COLS[t].index("code")
            fixed = []
            for r in data[t]:
                r = list(r)
                r[ic] = r[ic] or store.read_code(r[ip])
                if not r[ic]:
                    missing_code.append(r[ip])
                fixed.append(tuple(r))
            data[t] = fixed
        report = {t: len(rs) for t, rs in data.items()}
        report["scripts_without_code"] = len(missing_code)
        if dry_run:
            log(f"dry run, nothing written: {report}")
            return report
        pg = isinstance(dst, store.PG)
        with store.tx(dst) as c:
            for t in KEYED:
                cols = store.COLS[t]
                for r in data[t]:
                    store.upsert(c, t, dict(zip(cols, r)))
            sites = sorted({r[0] for t in FTS for r in data[t]})
            for t in FTS:
                cols = store.COLS[t]
                for s in sites:
                    c.execute(f"DELETE FROM {t} WHERE site=?", (s,))
                c.executemany(f"INSERT INTO {t}({', '.join(cols)}) VALUES ({','.join('?' * len(cols))})", data[t])
            for t in APPEND:
                cols = store.COLS[t]
                # Full-row multiset dedupe: rows with the same (tag, ts, task_id) but different payloads are distinct
                # attempts, and even byte-identical repeated rows keep their multiplicity beyond what the target has.
                have = Counter(_dedupe_key(t, r) for r in c.execute(f"SELECT {', '.join(cols)} FROM {t}").fetchall())
                new = []
                for r in data[t]:
                    key = _dedupe_key(t, r)
                    if have[key]:
                        have[key] -= 1
                    else:
                        new.append(r)
                marks = ",".join("?" * len(cols))
                if pg and t == "runs":
                    marks = "?,?,?,?::jsonb"
                c.executemany(f"INSERT INTO {t}({', '.join(cols)}) VALUES ({marks})", new)
                report[f"{t}_added"] = len(new)
        log(f"migrated {src_path} -> {_safe(target)}: {report}")
        for pth in missing_code[:10]:
            log(f"  no source for {pth} (file gone): that script only runs where its file is")
        return report
    finally:
        src.close()
        if isinstance(dst, sqlite3.Connection):
            dst.close()

def _safe(url: str) -> str:
    """The URL without its password, for logs."""
    import re
    return re.sub(r"://([^:/@]+):[^@]*@", r"://\1:***@", str(url))


def main(argv=None):
    ap = argparse.ArgumentParser(prog="python -m atlas.migrate", description=__doc__.split("\n")[0])
    ap.add_argument("--from", dest="src", default=str(store.DB), help="SQLite file (default ATLAS_DB)")
    ap.add_argument("--to", required=True, help="postgresql://... URL (or a SQLite file path)")
    ap.add_argument("--dry-run", action="store_true")
    a = ap.parse_args(argv)
    if not Path(a.src).exists():
        sys.exit(f"no such SQLite store: {a.src}")
    migrate(a.src, a.to, a.dry_run)


if __name__ == "__main__":
    main()
