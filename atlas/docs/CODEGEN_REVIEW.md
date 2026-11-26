> [!NOTE]
> **Decision record (19 Nov 2026):** this review is preserved as the reason the deterministic plan-DSL path stopped being the main product. Its reuse discussion predates shape reuse, HTTP replay and drift/patch healing; for the current architecture read `PLAN.md`, and for current numbers read `RESULTS.md`.

# Can we always generate the Playwright script from the map? (review, 19 Nov 2026)

**Short answer: no.** Deterministic generation from the map (plan DSL → code, no model writing code) covers
about **a quarter** of realistic tasks. For the rest, a model has to *write* the script once, while looking at
the map, and its run has to be checked. A model is **not** needed to *re-run* a verified script. Done that way,
it is accurate: **37/40 on CU dev3 with no false accepts** (38/40 after one harness fix). Two of the misses are
sites we cannot map at all.

All numbers below are dev3 (40 public CU tasks), 1 rep unless stated. dev3, books and Wikipedia are **dev sets**:
prompts were tuned on them (one fix after a pilot, see LOG). heldout3 was not touched.

## 1. Where deterministic generation works, and where it can't

Every dev3 task, sorted by what generating its script actually needs:

| | Category | What it needs | dev3 tasks | Example |
|---|---|---|---|---|
| **A** | Deterministic | The target page is in the map's index or behind a known link, and the value is a verified field, kv row or list | 11 | "open the ffprobe docs", "Snowman's UTF-8 bytes" (kv row) |
| **O** | Needs to see the page | One hop beyond what was mapped, or a choice between links the planner never saw (search results, version lists) | 9 | Hamlet → "Entire play"; "stable nginx, not mainline" |
| **X** | Value in prose or an unmapped table | The value sits in a sentence or a one-off table on a docs page; no stable field to map | 8 | "diameter of the Auxiliary Telescopes" (1.8m in prose) |
| **I** | Interaction the map doesn't hold | Tabs, client-side routing, widgets, the page after a submit | 10 | demoqa tabs; BlazeDemo search → choose → buy |
| **B** | Can't map | Bot challenge on every request | 2 | adaic, die.net |

Deterministic generation can only do **A** by construction (11/40 = 28%). Measured on the nav tasks where it ran,
it still missed category-O tasks: it planned blind and **stopped one hop short** every time (Hamlet index instead
of the full text, the CommonMark spec index instead of 0.30, the GDScript index instead of the reference).
Extending the DSL is a treadmill: each new op (sum, count_where, find_text) fixed one task and the next task
needed another.

**What can't be scripted by any method:** sites whose bot challenge blocks every scripted browser (2/40 here),
CAPTCHAs, 2FA prompts, and actions that need a person to confirm (Spider's confirmation flow covers writes).
Signed-in pages *can* be scripted, but only with a saved sign-in for that login state (§4).

## 2. The model path (`atlas/scriptgen.py`)

```
lookup → model writes run(page) from the map (verified selectors, known URLs, forms)
       → static guard → run → code checks → verifier call → accept
                                         ↘ repair with what the script saw (≤ 3 writes) → else abstain
```

The levers that made it accurate, roughly in order of impact:

1. **Grounding in the map.** The writer sees real URLs, verified selectors with stability scores, form fields
   and search actions, so it seldom guesses. Median prompt size is a few thousand tokens.
2. **Code checks with no model call.** The answer must be **verbatim on the final page**, the final page must be on
   the same site, and the run must not have crashed. This killed every invented answer in testing.
3. **A separate verifier call** sees the final URL, headings, links and page text. It must quote the answer from
   the page, and code checks the quote. When it fails a run it says what to click next.
4. **Repair with eyes open.** A second write gets the final page's links and text. 5 of the 37 passes needed this
   (Hamlet, MySQL JSON, MetaCPAN, Arch nginx, FileFormat heart); without the repair loop the score is 32/40.
5. **Abstain, never guess.** An unverified answer is withheld (the product then falls back to today's agent).
6. **Safety.** No imports beyond re/json/time/math, no files or processes, no new tabs. **No credentials**:
   scripts may detect a sign-in form and raise `SIGN_IN_REQUIRED`. They may type a password only when the user
   wrote that exact value in the task (e.g. "register with password Demo1234"). This was added after a test
   script read the demo password printed on a login page and signed itself in.
7. **Reuse.** A verified script is saved against the active map version. The same task re-runs it with **0 model
   calls** (1.8 s in the offline test). A re-map invalidates it.

## 3. Results

### dev3, model-written scripts (Claude Opus via the local CLI; OpenAI was blocked by the org spend limit)

| Kind | Opus script | gpt-6-luna baseline | gpt-6.1-sol baseline | DSL map arm (Luna / Sol) |
|---|---|---|---|---|
| nav | 10/10 | 17/20 | 20/20 | 13/18 / 15/17 |
| value | 9/10 → 10/10 with the parse fix | 11/20 | 16/20 | not run (quota) |
| search | 6/6 | 10/12 | 12/12 | not run |
| form | 6/6 | 10/12 | 12/12 | not run |
| title | 2/4 (2 unmappable sites) | 2/6 | 2/4 | not run |
| spa | 4/4 | **never ran (quota)** | **never ran (quota)** | not run |
| **all** | **37/40 (92%) → 38/40** | 50/70 (71%) | 62/68 (91%) | 28/35 nav only |

- **0 false accepts** in 40 runs. Mean 2.1 model calls and 1.1 script writes per task. Median 12 s end to end
  (the CLI adds ~1–2 s per call). About $0.10 per task at Opus prices.
- **The one model-side miss was my bug.** On MySQL MEDIUMINT the script found "3 bytes" on the right page; the
  verifier said pass, but its JSON escaped `'` as `\'`, my parser rejected it, and an unreadable verdict counted
  as "fail" three times. Fixed twice over (the parser accepts it; an unreadable verdict is asked again). The rerun
  passes in 3 calls.
- **Not like for like.** Opus is a stronger model than gpt-6-luna and gpt-6.1-sol. The rows above say what
  map-grounded, verified scripts *can* reach, not that they beat the gpt baseline. The gpt runs of the same arm
  are ready (`--arms script,script+fallback`) and need the OpenAI limit raised (about $1–2 on 6.1-sol, SPECULATIVE).
- **Correction to my earlier report.** The dev3 baseline was **not** complete. 21 of 160 rows (all 16 SPA, 5 title)
  failed on the OpenAI quota, not on the task. On the rows that ran: **Luna 71%, Sol 91%** (I had said 62% / 78%
  and "SPA 0%"). The summariser now leaves quota rows out and says how many.

### Per task

DSL = deterministic map arm, baseline = today's one-shot driver; cells are passes/runs, "–" = not run (quota).

| task | kind | cat. | DSL Luna / Sol | baseline Luna / Sol | Opus script |
|---|---|---|---|---|---|
| nav_ffmpeg_ffprobe | nav | A | 2/2 / 2/2 | 2/2 / 2/2 | pass (2 calls) |
| nav_mit_hamlet | nav | O | 1/2 / 2/2 | 2/2 / 2/2 | pass (3 calls, repaired) |
| nav_fish_tutorial | nav | A | 2/2 / 2/2 | 2/2 / 2/2 | pass (2 calls) |
| nav_godot_gdscript | nav | O | 0/2 / 2/2 | 0/2 / 2/2 | pass (2 calls) |
| nav_mysql_json | nav | A | 2/2 / 2/2 | 2/2 / 2/2 | pass (3 calls, repaired) |
| nav_commonmark_030 | nav | O | 0/2 / 0/2 | 1/2 / 2/2 | pass (2 calls) |
| nav_freedesktop_desktop_entry | nav | A | 2/2 / 2/2 | 2/2 / 2/2 | pass (2 calls) |
| nav_erlang_getting_started | nav | A | 2/2 / 2/2 | 2/2 / 2/2 | pass (2 calls) |
| nav_mslearn_keywords | nav | A | 2/2 / 1/1 | 2/2 / 2/2 | pass (2 calls) |
| nav_express_middleware | nav | A | – | 2/2 / 2/2 | pass (2 calls) |
| value_commonmark_028 | value | X | – | 2/2 / 2/2 | pass (2 calls) |
| value_ffmpeg_codename | value | X | – | 0/2 / 2/2 | pass (2 calls) |
| value_mysql_mediumint | value | X | – | 0/2 / 2/2 | FAIL (verdict parse bug); rerun pass |
| value_colorhexa_websafe | value | A | – | 1/2 / 2/2 | pass (2 calls) |
| value_fileformat_snowman | value | A | – | 2/2 / 2/2 | pass (2 calls) |
| value_exif_gpsaltref | value | X | – | 0/2 / 0/2 | pass (2 calls) |
| value_crummy_bs3 | value | X | – | 2/2 / 2/2 | pass (2 calls) |
| value_eso_vlt_at | value | X | – | 0/2 / 0/2 | pass (2 calls) |
| value_khronos_gl46 | value | X | – | 2/2 / 2/2 | pass (2 calls) |
| value_mslearn_decimal | value | X | – | 2/2 / 2/2 | pass (2 calls) |
| search_metacpan_moose | search | O | – | 2/2 / 2/2 | pass (3 calls, repaired) |
| search_hex_plug | search | O | – | 2/2 / 2/2 | pass (2 calls) |
| search_archlinux_nginx | search | O | – | 2/2 / 2/2 | pass (3 calls, repaired) |
| search_godot_signals | search | O | – | 2/2 / 2/2 | pass (2 calls) |
| search_fileformat_heart | search | O | – | 0/2 / 2/2 | pass (3 calls, repaired) |
| search_erlang_lists | search | O | – | 2/2 / 2/2 | pass (2 calls) |
| form_demoqa_textbox | form | I | – | 2/2 / 2/2 | pass (2 calls) |
| form_demoqa_practice | form | I | – | 2/2 / 2/2 | pass (2 calls) |
| form_formy_complete | form | I | – | 0/2 / 2/2 | pass (2 calls) |
| form_blazedemo_purchase | form | I | – | 2/2 / 2/2 | pass (2 calls) |
| form_aito_contact | form | I | – | 2/2 / 2/2 | pass (2 calls) |
| form_guru99_register | form | I | – | 2/2 / 2/2 | pass (2 calls; rerun with the credential guard: pass, 4 calls) |
| title_adaic_protected | title | B | – | 0/2 / 0/2 | FAIL (no map: bot challenge; 0 calls) |
| title_mit_romeo | title | A | – | 2/2 / 2/2 | pass (2 calls) |
| title_die_nl | title | B | – | 0/2 / 0/1 | FAIL (no map: bot challenge; 0 calls) |
| title_babel_typescript | title | A | – | – | pass (2 calls) |
| spa_devdocs_flat | spa | I | – | – | pass (2 calls) |
| spa_elm_repeat | spa | I | – | – | pass (2 calls) |
| spa_letcode_total | spa | I | – | – | pass (2 calls) |
| spa_demoqa_origin | spa | I | – | – | pass (2 calls) |

### Does the map itself still need a model?

Probably not, for this path (SPECULATIVE: 15 tasks, 1 rep). A subagent built a code-only labeller (`nollm_map.py`)
and mapped 8 dev3 sites: **15/15 vs 14/15** with the model-labelled maps (the one difference was the verifier parse
bug), **$0 vs $1.74** mapping cost, 3× faster labelling, with a 30% larger prompt. The script writer leans on the
page/link index and raw selectors, which code builds. The DSL path, which sees only names, is untested this way.

## 4. Login states (one map per state)

Signed-in pages are different page kinds (`secure_area` replaces `login_page` in the demo), so each login state
gets its own map, keyed `<site>#<state>`. Cookies come from a saved Playwright storage state or Spider's
encrypted session store, and are handed to every browser context through a temporary file, never written into a
map, script or log. While signed in, the crawl never follows logout or destructive links. Signed-in maps are
exported to `maps_private/` (gitignored) because they contain personal data. When a session expires, the
staleness check reports `auth_expired` and **refuses to heal**: healing then would map signed-out pages under a
signed-in key. Demo (`eval/auth_demo.py`, the-internet.herokuapp.com, public demo login):

- **Signed in:** the task "report the Secure Area sub-heading" was answered and verified in 2 calls.
- **Signed out:** the script raised `SIGN_IN_REQUIRED` after 1 call and stopped, typing nothing.
- **Expired session:** `auth_expired`; heal refused.

SPECULATIVE / not built: sharing one signed-in map across users (it needs personal values scrubbed first);
detecting role differences within a state (admin vs member pages).

## 5. Recommendation

Route by category, cheapest first:

1. **A tasks:** the deterministic DSL with one cheap planner call (Luna) plus the code grounding checks. It's
   fast (~5 s) and cheap, and accurate enough when the target is in the index.
2. **Everything else, or when A fails its checks:** a model-written script with the verifier and ≤ 3 writes.
3. **A verified script for the same task:** re-run it with 0 calls.
4. **Nothing verified:** fall back to today's agent. Never return an unverified answer.

The next measurement that matters is the same `script` arm on gpt-6.1-sol and gpt-6-luna, which is blocked only
by the OpenAI org limit. Then parameterised scripts ("price of book {title}"), so one verified script serves a
whole task family rather than one exact task.
