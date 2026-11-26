"""Re-grade stored shape_eval rounds with cached page text. No browser or model."""

import argparse
import hashlib
import json
import sys
from pathlib import Path


def fold(value):
    return " ".join(str(value or "").split()).casefold()


def select_proxy(task, label, read_cache):
    markers = task["end_markers"]
    suffix = markers.get("path_suffix")
    for url in (label["final_url"], task["prelabel_url"]):
        if markers["url_contains"] in url and (
            not suffix or url.rstrip("/").endswith(suffix.rstrip("/"))
        ):
            if text := read_cache(url):
                return url, text
    return None, None


def rescore_row(tag, row, task, label, read_cache, grade_observation):
    def passes(page_text):
        return bool(grade_observation(task, url, page_text, answer=answer or "", completed=True)[0])

    old = row["correct"] is True
    answer = row.get("answer")
    reason = row.get("grade_reason")
    url, text = select_proxy(task, label, read_cache)
    result = {
        "tag": tag, "phase": row["phase"], "id": task["id"], "old": old,
        "answer": answer, "label_match": fold(answer) == fold(label["answer"]), "reason": reason,
    }
    if old:
        result.update(new=True, how="stored pass (monotone)")
        if text is not None and answer:
            result["proxy_check"] = passes(text)
    elif "answer is not in the page text" not in (reason or ""):
        result.update(new=False, how="fail not text-driven (unchanged)")
    elif text is None:
        result.update(new=None, how="no stored or cached page text")
    else:
        result["proxy_old8000"] = passes(text[:8000])
        result.update(
            new=passes(text), how="proxy: cached HTTP text of labelled URL",
            proxy_url=url, answer_pos=fold(text).find(fold(answer)),
        )
    return result


def print_summary(tag, rows):
    newly = [row for row in rows if row["new"] and not row["old"]]
    print(
        f"{tag}: old {sum(row['old'] for row in rows)}/{len(rows)}  "
        f"new {sum(row['new'] is True for row in rows)}/{len(rows)}  "
        f"newly passing {len(newly)} (label-exact {sum(row['label_match'] for row in newly)}/{len(newly)})  "
        f"ungradable {sum(row['new'] is None for row in rows)}  proxy-cross-check of stored passes: "
        f"{sum(row.get('proxy_check') is True for row in rows)}/{sum('proxy_check' in row for row in rows)}"
    )
    for row in rows:
        if not row["old"]:
            print(
                "   ", row["phase"], row["id"], repr(str(row["answer"])[:45]), row["how"],
                "new=", row["new"], "label=", row["label_match"],
                "old8000proxy=", row.get("proxy_old8000"), "pos=", row.get("answer_pos"),
            )
    bad = [(row["phase"], row["id"]) for row in rows if row.get("proxy_check") is False]
    if bad:
        print("    stored passes the proxy page does not confirm:", bad)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--heldout-dir", type=Path, required=True)
    parser.add_argument("--output", type=Path, help="default: HELDOUT_DIR/rescore/rescore_whole_page.json")
    parser.add_argument("tags", nargs="+", help="stored round tags, e.g. r0 r10")
    args = parser.parse_args(argv)

    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
    from atlas.baseline_runner import PAGE_TEXT_GRADE_CAP
    from eval.dev3 import _cu

    grade_observation = _cu()["probe"].grade_observation

    heldout = args.heldout_dir
    tasks = {task["id"]: task for task in json.loads((heldout / "tasks.json").read_text(encoding="utf-8"))}
    labels = json.loads((heldout / "labels.json").read_text(encoding="utf-8"))
    labels = labels.get("labels", labels)

    def read_cache(url):
        key = hashlib.md5(url.encode(), usedforsecurity=False).hexdigest()
        path = heldout / "pages" / f"{key}.txt"
        return path.read_text(encoding="utf-8")[:PAGE_TEXT_GRADE_CAP] if path.exists() else None

    results = {}
    for tag in args.tags:
        path = heldout / "results" / f"dev3_shape_claude-sonnet_h5_{tag}.jsonl"
        rows = (json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line.strip())
        results[tag] = [
            rescore_row(tag, row, tasks[row["task_id"]], labels[row["task_id"]], read_cache, grade_observation)
            for row in rows
        ]
        print_summary(tag, results[tag])
    output = args.output or heldout / "rescore" / "rescore_whole_page.json"
    output.parent.mkdir(parents=True, exist_ok=True)
    output.write_text(json.dumps(results, indent=1), encoding="utf-8")


if __name__ == "__main__":
    main()
