"""Report uncapped page-text sizes and expected-answer positions from saved text or live pages."""

import argparse
import json
import sys
from pathlib import Path

UA = (
    "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) "
    "Chrome/130.0 Safari/537.36"
)
DEV3_FILES = ("dev3_baseline.jsonl", "dev3_map.jsonl", "dev3_script_opus.jsonl")


def compose_text(data):
    headings = "\n".join(" ".join(h.split()) for h in data.get("headings") or [] if h.strip())
    body = data.get("text", "")
    return f"{headings}\n{body}" if headings and body.strip() else headings or body


def measure(url, data, targets):
    text = compose_text(data)
    folded = text.casefold()
    positions = {}
    for _, task_id, expected in targets:
        if expected and task_id not in positions:
            positions[task_id] = folded.find(str(expected).casefold())
    return {"url": url, "chars": len(text), "sets": sorted({name for name, _, _ in targets}), "answer_pos": positions}


def print_summary(row):
    outliers = {key: pos for key, pos in row["answer_pos"].items() if pos > 8000 or pos < 0}
    print(row["chars"], row["url"], outliers, flush=True)


def live_targets(heldout, dev3_results, dev3_tasks):
    targets = {}
    labels = json.loads((heldout / "labels.json").read_text(encoding="utf-8"))
    labels = labels.get("labels", labels)
    for task in json.loads((heldout / "tasks.json").read_text(encoding="utf-8")):
        task_id = task["id"]
        for url in {labels[task_id]["final_url"], task["prelabel_url"]}:
            targets.setdefault(url, []).append(("heldout5", task_id, task["expected_answer"]))

    expected = {task["id"]: task.get("expected_answer") for task in dev3_tasks}
    for filename in DEV3_FILES:
        with (dev3_results / filename).open(encoding="utf-8") as rows:
            for line in rows:
                row = json.loads(line)
                url = row.get("final_url") or (row.get("last_run") or {}).get("final_url")
                if url and url.startswith("http"):
                    task_id = row["task_id"]
                    targets.setdefault(url, []).append(("dev3", task_id, expected.get(task_id)))
    return targets


def measure_live(heldout, dev3_results):
    root = Path(__file__).resolve().parents[2]
    sys.path[:0] = [str(root / "atlas"), str(root)]
    from playwright.sync_api import sync_playwright

    from atlas.baseline_runner import PAGE_TEXT_JS
    from bench.tasks_dev3 import DEV3_TASKS

    js = PAGE_TEXT_JS.replace("raw.slice(0, 200000)", "raw")
    assert js != PAGE_TEXT_JS
    targets = live_targets(heldout, dev3_results, DEV3_TASKS)
    results = []
    with sync_playwright() as pw:
        browser = pw.chromium.launch(headless=True)
        for url, tasks in sorted(targets.items()):
            context = browser.new_context(user_agent=UA)
            try:
                page = context.new_page()
                page.goto(url, wait_until="domcontentloaded", timeout=30000)
                page.wait_for_timeout(1500)
                row = measure(url, page.evaluate(js), tasks)
                print_summary(row)
                results.append(row)
            except Exception as error:
                results.append({"url": url, "error": str(error)[:200]})
                print("ERR", url, str(error)[:120], flush=True)
            finally:
                context.close()
        browser.close()
    return results


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--observations", type=Path, help="JSON array of pre-extracted pages and answer targets")
    mode.add_argument("--live", action="store_true", help="visit URLs in headless Chromium")
    parser.add_argument("--heldout-dir", type=Path, help="heldout5 input directory for --live")
    parser.add_argument("--dev3-results-dir", type=Path, help="dev3 results directory for --live")
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args(argv)

    if args.live:
        if args.heldout_dir is None or args.dev3_results_dir is None:
            parser.error("--live requires --heldout-dir and --dev3-results-dir")
        results = measure_live(args.heldout_dir, args.dev3_results_dir)
    else:
        observations = json.loads(args.observations.read_text(encoding="utf-8"))
        results = [measure(page["url"], page, page["targets"]) for page in observations]
        for row in results:
            print_summary(row)
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(json.dumps(results, indent=1), encoding="utf-8")


if __name__ == "__main__":
    main()
