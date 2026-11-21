# Our failures only, and the fixes (21 Nov 2026, evening)

From now on a failed row counts only if it is **our** fault. A row is **external** (left out of n) only with evidence
that the site was down (5xx, Cloudflare 52x), unreachable, or challenging or blocking our browser. That evidence
comes from the run itself (`out["external"]`: `atlas/siteprobe.py`, or first-contact mapping in
`atlas/automap.py`) or from a plain GET of the start URL (`eval/fault.py`). Everything else is ours: a missing map,
our own check refusing a right answer, prompt rules, flaky scripts, grader strictness. Nothing is bypassed.

## Statistics

| run | A | B | C | D | total (ours only) | external rows | false accepts | wall | $ |
|---|---|---|---|---|---|---|---|---|---|
| fast, before fixes (as run 21 Nov 16:31) | 34/36 | 34/36 | 29/31 | 34/36 | **131/139 (94.2%)** | 12 | 0 | 795 s | 1.95 |
| seq, before fixes | 33/36 | 35/36 | 30/31 | 34/36 | **132/139 (95.0%)** | 12 | 0 | 2630 s | 1.65 |
| **fast, all fixes (one clean run, 21 Nov ~19:30)** | **36/36** | **36/36** | **30/31** | **35/36** | **137/139 (98.6%)** | 12 | **1** (fixed since) | **432 s** | 1.61 |

The "before" rows are counted under today's rules: adaic and die.net count as external because first-contact
mapping now shows they block the browser. Under the old raw counting the same runs were 131/151 and 132/151.

The fixed run was also faster (432 s vs 795 s) because failing tasks now stop early instead of spending three
writes, plus 90 s timeouts, on a site that is down.

## Every failure, whose fault, and what was done

| task | rows | fault | cause | fix | size | result |
|---|---|---|---|---|---|---|
| FileFormat.Info heart + snowman | 8/run | external | Cloudflare 521, origin down all day | stop after 1 shot when the start URL is down (`siteprobe`) | simple | 1 call instead of 3; no answer is possible |
| linux.die.net nl | 2/run | external | Cloudflare "Just a moment..." to headless Chromium (plain GET gets 200) | first-contact mapping tries, records the challenge | simple | not bypassed |
| adaic.org protected types | 2/run | external | ERR_HTTP2_PROTOCOL_ERROR to the browser; "Robot Challenge Screen" on 19 Nov (plain GET gets 200) | crawl now keeps load errors so this reads browser_blocked | simple | not bypassed |
| MIT Hamlet / Macbeth | 2–4/run | **ours** | correct page, answer from `<title>`; our check wanted it in body text | grounding accepts the document title | simple | 0/4 → 4/4 |
| Guru99 register | 2–3/run | **ours** | prompt said never type a password; the guard allows one the task gives | prompt matches the guard (literal value only) | simple | 0/3 → 3/3 |
| Godot signals | 1–2/run | **ours** | Read the Docs opens a search pop-up on focus; a `fill()`ed value is dropped, `q=` submitted | writer told to use `search_form` (types into whatever has focus) | simple | 8/8 over two runs |
| Godot nodes (one row) | 1 | **ours** | model typo'd the host (`docs.godengine.org`), 30 s DNS wait | scripts with off-site URLs are rejected before running | simple | covered by test |
| ESO VLT exact repeat | 1 | **ours, false accept** | verified run tightened `1.8-metre` → `1.8m`; the exact repeat re-verified but returned the raw `1.8-metre` | exact repeats use the verifier's quote, as writes and shape reuses already did | simple | test fails before, passes after |
| DevDocs `includes` (new value) | 1 | **ours** | the item is named by what it does; the script regex-matches method descriptions and found 2 | **larger**: the model should choose from the list the script reads | larger | 2 of 3 full runs passed; not fixed |

One idea was tried and dropped. A stricter `search_form` (visible-only locator, value check) made Godot worse
(1/8): the visible-only locator picked the box hidden under the pop-up. It was reverted the same hour.

## Left open

- DevDocs-style "the item that does X" tasks need a pick step (script lists candidates, model chooses). This is
  the only remaining failure of ours.
- adaic and die.net serve plain HTTP clients but block headless Chromium. A plain-HTTP path for read-only tasks
  would answer them. That is a policy decision, not a bug: is reading a page a site serves openly over plain HTTP
  acceptable when it blocks browsers?
- `final_text` is cut at 8000 characters. An answer further down a long page would be refused as "not verbatim".
  It did not happen in this set.

Spend for all of this: the clean fixed run cost $1.61, the targeted reruns about $0.65. Ledger $21.40 of the $30
cap.
