# Next release notes (since v1.2.0)

Prepared on 26 Dec 2026. **Not released.** A release needs Alex's yes.

**A safety and feature release. Please update if you use Compass for bookings, orders or forms.**

## What was wrong and is fixed

### Safety and approvals

- **Compass asks you directly before anything final (#328, #413).** Over MCP, steps that buy, pay, post, send, delete or book are put to you through MCP elicitation rather than taking the agent's word. If your app does not support elicitation, Compass refuses those steps unless started with `--trust-agent-confirm`.
- **One yes covers one thing (#413).** Approval is tied to the specific item and action shown, expires a few seconds after its step, and a yes to one kind of commit (such as deleting) does not allow another (such as paying).
- **Unapproved sends closed (#383, #389, #402).** Blocked sends without approval on "Save this search", searches that also subscribe, GraphQL mutations, `select` `onchange` submits, requests sent as a page closes (`pagehide`/`keepalive`), non-POST requests on search paths (`DELETE`/`PUT`), and acting addresses (`/cancel/12`, `/delete/42`) opened by frames or redirects while saved steps run ahead.
- **No stale form values booked on repeats (#399).** In 1.2.0, if a form already held a value (such as a date, room or number of guests) that the first run did not type, a repeat for another value could send the old value and report it as verified. Compass now refuses to send the old value, including for routes saved by 1.2.0.

### Repeat accuracy

- **Stale numbers no longer count as proof (#393).** A page that shows a number from before and replaces it a moment later no longer returns the old number as verified.
- **Right person, right item, right row (#330, #377, #388, #403, #407, #411, #412, #416, #417, #419, #422).** Fixed repeat misreads when a search returns several people ("Last, First"), when a link holds an unrelated number, when a value stands on another item's card, when a number is still counting up, when a table's row count changes, when a unit is written out ("185 centimetres"), and when "the one with the most ..." runs on a list whose order changed.
- **"-$120" is less than "$25" (#431).** In a list with amounts above and below zero, a minus before the currency sign was ignored, so "the lowest balance" could name the wrong account.
- **Dropdown choices are not clicked twice (#430).** A clicked dropdown option counts as chosen and is not clicked a second time.

### Clean install, errors and browser reliability

- **Fallback to local Chrome or Edge (#377).** `act_start` now uses Chrome or Edge when Playwright's own Chromium is not installed.
- **Dead browser drivers restart automatically (#395).**
- **No crash when `browser-use` is not installed.** `compass run` and MCP `compass_run` now return a clear error instead of raising `ModuleNotFoundError` on a default install (without `[all]`).
- **Clear missing-key errors.** When `OPENAI_API_KEY` is unset, `compass run`, `compass act`, `compass watch`, `compass_run` and `compass_act` report the missing key plainly instead of showing `model_error` or waiting between watch intervals.
- **Plain messages for bad addresses and hanging pages.** Invalid URLs and page-load timeouts no longer dump raw Playwright call logs; `--http` without `--token` exits with a clean usage error.
- **`compass stats` and `compass_stats` count action routes.** Routes saved by `act` / `act_done` are now included in `skills_learned` and `sites_known`.
- **Python API matches `README.md`.** Added `Compass.watch(...)` and forwarded `trace_dir=` on `compass.act(...)`.

## What is new

- **One MCP workflow for tasks and lookups (#378, #385, #386).** `act_start` / `act_step` / `act_done` handle lookups as well as interactive tasks, with shorter page views (main-content focus, deduplicated site chrome, diffs while staying on a page) and faster lazy-loaded startup.
- **Many things at once (#377, #380).** `compass.act_each`, `compass act --each`, and `others` in `act_start` learn the way on the first item and run the rest side by side (read-only).
- **Watch a page for changes (#392).** `compass watch`, `compass.watch` and `Compass.watch` re-check on a schedule (`--every`), re-verify a change 45 seconds later, never send forms, and support `--until-change` and `--max-usd`.
- **Lists, tables and sums (#377, #421).** Read paginated lists into `metadata["data"]`, pick lowest/highest/filtered/counted rows in code, and compute sums or differences from values across pages (`keep` / `worked`).
- **Reuse saved steps on similar tasks (#383, #421).** New tasks on a known site can reuse matching saved steps (`saved_pieces` over MCP) and `resume` in `act_step` lets a saved route finish after one manual step.
- **Vision, pictures, downloads, sessions and browser choice (#377, #392).** `see` step in MCP for maps/charts/drawings; `picture=` / `--picture` / `picture=True` to save the answer page; `download_dir=` / `--downloads` to keep downloaded files; `BrowserChoice` (`--browser`, `--show`, `--locale`, `--timezone`, `--location`); HTTP Basic Auth in URLs (`https://name:password@host/`); stateful `compass.session` / `Compass.session` / `continue_session`; and `compass forget` / `act_forget`.
- **Harder form controls (#377).** Calendars, split day/month/year boxes, custom and searchable dropdowns, and table row/column lookups.
- **Default model updated.** Python, CLI and `--enable-llm` now default to `gpt-6.2-sol` (was `gpt-6.1-sol`).

## Public Python API and upgrade notes

- **Removed or renamed in `compass/__init__.py`:** None. All 15 public names from `v1.2.0` (`Agent`, `Compass`, `CompassAgent`, `CompassHistory`, `CompassResult`, `CompassStore`, `PageEvidence`, `__version__`, `act`, `default_db_path`, `format_stats`, `reset_stats`, `run`, `start`, `stats`) and all `Compass` methods (`run`, `act`, `wait_learning`, `stats`, `close`) are unchanged.
- **Added to `compass/__init__.py`:** `act_each`, `watch`, `session`, `LiveActionSession`, `BrowserChoice`, `ApprovalError`, `ApprovalPreview`, `ApprovalToken`, `attachment_metadata`, `capture_commit_preview`, `HandoffContext`, `validate_fallback_outcome`, and visual helpers (`VisualClickResult`, `VisualCrop`, `VisualError`, `VisualLease`, `capture_visual_crop`, `capture_visual_lease`, `click_at_with_lease`).
- **MCP tool defaults changed:** The 9 older manual lookup tools (`session_open`, `page_read`, `page_act`, `save_skill`, `find_skill`, `run_skill`, `get_site_map`, `report_failure`, `trace_get`) are off by default. Use `act_start`, `act_step` and `act_done` instead, or pass `--lookup-tools` to bring the old tools back (including lookup skills saved in 1.2.0 and earlier).
- **Saved routes from 1.2.0 keep working.** Stricter checks mean some repeats (such as values only in the URL or dates formatted differently) will ask the model once more.

## Known limits

- **Benchmark results (`benchmarks/`):**
  - Tasks (sets 19–21 and 23–27 combined, 477 paired tasks on 95 sites vs Browser Use 1.0.12): 451 of 477 right vs 474 of 477 (12 wrong, 14 no answer); repeats averaged 9.5s vs 19.7s (2.1 times faster) and $1.00 vs $2.95 per 100 (2.96 times cheaper). On hard multi-step tasks, repeats save little time today (hard set 1: 35 of 40 right vs 40, repeats 1.4 times faster; 21 hard tasks in set 27: 37.9s vs 32.8s).
  - MCP agent tasks (sets 1 to 4, 240 paired tasks vs Playwright MCP): 236 vs 227 right, but 1.4 to 1.7 times the cost, and 1.3 times the time in sets 3 and 4.
  - Lookups (`benchmarks/blind_v4`, 400 paired lookups on 20 sites vs Browser Use 1.0.12): 400 of 400 right for both; repeats averaged 2.9s vs 9.3s and $0.45 vs $1.03 per 100.
- **Approvals are a safeguard, not a guarantee.** Commit-word matching is English only; an unlabelled button sending an uninformative request counts as an ordinary send. Check important bookings and orders yourself.
- **Send paths not yet caught:** delayed timers outside the approval window, responses streaming longer than 1.5 s, polling pages, requests from pop-up windows, WebSockets opened by a worker, and a last request sent by a frame as a window closes.
- **Unusual pre-filled controls:** a pre-filled value repeated in a result heading behind a question-like button ("Get room"), a button that only opens a page ("Hold room"), or a script-set link address can still carry the old value.
- **Blocked first step:** after a first step fails because an overlay covers the button, what the page sends later may be treated as if the step had succeeded.
- **Bot checks and sign-ins:** Compass stops rather than bypassing human checks, and saved sessions (`compass login`) cannot be reused on sites that keep login state only in `sessionStorage` or tie it to one browser.

- **Lists of amounts:** "($120)" in brackets is compared as 120, and when a list over several pages cannot be compared, the answer may come from its last page. When the page has two lines that fit what the model expected, the wrong one may be taken.

## To do on the day

1. Alex says yes.
2. Bump the version in `pyproject.toml`, `compass/__init__.py`, `server.json`, `README.md`, and `web/public/` (`install.md`, `check.py`).
3. Full test suite green on GitHub on that commit; build the wheel from it; install in a clean environment and run one task.
4. GitHub release with the wheel. PyPI only by hand (`publish.yml`), if Alex wants it.
