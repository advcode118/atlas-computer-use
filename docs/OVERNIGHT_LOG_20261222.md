# Compass, 22 December 2026: running log

One file to read in the morning, newest section last. Money: Alex's cap for this work is **$5** in total, on the shared ledger, which stood at $74.523435 when the work began.

## Decisions for Alex

- **Default model.** `gpt-6.2-sol` gave the same steps and answers as `gpt-6.1-sol` on the same prompts, at the same price, about 40% faster per call (router 1.9 s against 2.9 s, action turn 2.4 s against 4.2 s). Not changed here: both tools in the benchmark must use one model.
- **Where agents' downloads go.** The local MCP server keeps files a task downloads in `~/.compass/downloads`. Before, they were deleted. Say so if you want that off by default.
- **Old trace files** may hold a password that someone wrote inside an address (`https://name:password@host`). New runs never write it. Nothing was deleted.
- **A ledger slip.** About $0.061 of early model-comparison calls ran without the ledger. They were entered by hand (tag `effort_ab_entered_by_hand`) and the script was fixed.

## 1. Reuse work, set 20 to set 21 (branch `t3/blind20-efficiency`)

What was slow or wrong, why, and what was done. "Ours" means the fault was Compass's.

| Found | Root cause | Whose | Result |
|---|---|---|---|
| Compound interest wrong | answer learned by its place in a table | ours | read by the label the task asks for |
| Hotel prices wrong (3, set 21) | the room steered no step, and the saved line shape ("... /Per Night") fits every card | ours | read from the card of what the task names; a line that fits several things proves nothing |
| Reworded task went cold (20 s) | the router was shown the words of one product ("- Black (MK270)") and refused | ours | those words are left out; 20 of 20 rewordings of set 20 route, and no other question does |
| A good route replaced after one odd value | a repair always replaced the route | ours | kept beside it while the route works for other values |
| Museum repeats 14 to 17 s | names that start with "The", and addresses that describe the thing after its name | ours | 4 to 5 s in the free replay |
| Recipe repeats 11 to 12 s | all nutrition facts run together in one line | ours | the number is found by the label right before it |
| Up to 68 s and 3 calls on a bot check | Cloudflare's wording was not recognised | ours | stops at once and says so. Bot checks are never worked round |
| Browser Use "wrong" 5 times (set 21) | the frozen grader refuses number answers of more than 200 characters | the grader | published as graded, with a reading by hand beside it |
| `Michel Bulgak` (set 20) | typed wrongly at freeze time | the answer key | stated in `RESULTS.md` |

Set 21, sites this work had never seen: repeats 3.7x faster than Browser Use (set 20: 2.4x) and 7.3x cheaper; 52 of 55 right against 55 of 55 read by hand. See `benchmarks/actions_v1/RESULTS.md`.

Tried and dropped: matching a product by its name followed by another word ("ThinkPad T460S Ultra Thin"): the same rule would take the "iPhone 15 Pro" for the iPhone 15.

### Set 22, the 30-task check (01:30)

Free replays of sets 20, 18 and 17 first: 0 wrong in 165 repeats. Then the check itself: **28 right, 1 wrong, 1 unsure, $0.22. It fails its own bar (no wrong answer).**

| Miss | Whose | Root cause | Result |
|---|---|---|---|
| 1979's winner given for 1986, on an exact repeat | ours | last night's rule for look-alike lines left out exact repeats | fixed, with a test |
| Unsure after 76 s | the site | baseball-almanac.com stopped answering | nothing to fix |
| 34 s for the Nurse Shark (right) | ours | its only link was in a closed menu | fixed, with a test |
| Two 20 s waits (right) | the model service, and our limit | a call stalled; we asked again only after 20 s | limit 8 s for short calls |

Spend so far: **$4.55 of $5**. About $0.45 is left.

## 2. What browsers and other tools can do that Compass cannot

Measured with 45 small local pages, one skill each, through Compass's own page driver with no model.

Works: alerts, confirms, all input types, rich text boxes, frames in frames, downloads and PDFs behind a link, popups, hover menus, suggestions, drag and drop, shortcuts, clickable drawings, JSON and text addresses.

Does not, ranked by how much people would miss it:

1. **Anything inside a web component (open shadow DOM).** Only the one under the middle of the screen is looked into. Browser Use, Playwright MCP and Stagehand all read them.
2. **Several facts or a list as the answer** ("the five cheapest, with prices"). Stagehand and Browser Use return data of a given shape; Compass gives one line.
3. **Upload through a styled button**, where the file input is hidden. Very common.
4. **Keeping a downloaded file** after `compass.act`: it is read, then deleted.
5. **A PDF as the start address.**
6. **Double click, right click, several choices in one list, sliders built from a `div`.**
7. **The user's own browser** (a running Chrome, or a choice of Chrome, Edge, Firefox).
8. **Deleting one saved route.**
9. **A picture of the result page.**
10. Answering a `prompt()`, text that only a picture's description or a tooltip gives, copy buttons, location.

## 3. What was built from that list (all draft PRs, stacked in this order, none merged)

| PR | What it adds | Gap closed |
|---|---|---|
| #331 | Reads and uses web components (open ones) | 1 |
| #332 | Upload through styled buttons, `downloads=` folder, a PDF as the start address | 3, 4, 5 |
| #333 | Dates in the box's own format, sliders, several choices, double and right click, `prompt()` | 6, part of 10 |
| #334 | Lists and several facts as an answer, with `metadata["data"]`; lists replay with no model | 2 |
| #335 | Chrome, Edge or a running browser, `--show`, language, time zone, location | 7, part of 10 |
| #336 | All saved routes are looked at (it was the 12 most used); list them and forget them | 8 |
| #337 | Facts from several pages compared, and repeated for other things with no model | new |
| #338 | A picture or PDF of the page the answer came from | 9 |
| #339 | The answer is known by the line that says it, not one that happens to hold it | track 1 |

Not done from the list: text that only a picture's description or a tooltip gives, copy buttons, a sign-in box of the browser itself (HTTP 401).

**Firefox and Safari: not worth it now.** Every page Compass was tried on works in Chromium, Chrome or Edge. The page scripts would need their own checks in each engine, and nobody's sign-ins would come along any more than they do now.

### Found on the way

| Found | Root cause | Whose | Result |
|---|---|---|---|
| A set 22 replay gave the old wrong answer (Pirates for the Mets) | the stack had branched one commit before that fix reached `main` | ours, process | `main` merged up through all ten branches; 0 wrong since |
| "Travel" given as the row's name for Mystery | the name came from the page's sidebar, not the task | ours | names come from the task's words, with a test. Not rechecked with the paid model |
| Lists learned nothing, silently | two page scripts used one variable name | ours | each script has its own scope, with a test |
| `headless=False` did nothing | it was never passed on | ours | fixed in #335 |

## 4. Repeats that still need the model

The free replays said 37 of 94. Most were the replay's own fault: its stand-in router could not tell which value a reworded task names ("melting points" for Nickel). The values are now written down per task (`dev/ghost_values.json`), so what is left is real:

| Family | Why | Whose | Result |
|---|---|---|---|
| Lighthouse town (set 22), 3 repeats | "choose Oregon, press Go": the Go button was taken for one that might have done something about that one lighthouse | ours | fixed, with a test; all 3 right with no model on the real site |
| J D Wetherspoon (set 20) | two companies on the register have exactly that name | the task | left: the model has to choose |
| ThinkPad T460S (set 20) | the link says "T460S Ultra Thin": the same shape as "iPhone 15 Pro" for iPhone 15 | ours, on purpose | left: a wrong product is worse than one model call |
| "Related" tasks | another question about the same page | nobody's | fixed later in part, see #351 |

Tried and dropped: going straight to the last fixed link of a route. It would have helped 5 of 629 saved replays, 5.5 s out of 1,919 s.

Spend so far: **$4.68 of $5**. About $0.32 is left.

## 5. Built between 02:30 and 05:00 (draft PRs, stacked on the ones above, none merged)

| PR | What it does | Track |
|---|---|---|
| #340 | Reworded tasks: the words of a saved task are compared before a model is asked | 1 |
| #341 | A slow download is waited for, and one that fails is reported | 1 |
| #342 | Facts that only a picture's description or a tooltip gives | 2 |
| #343 | One short question when one link is unclear, where it redid the whole task (25-48 s, now 5-7 s) | 1 |
| #344 | The same for an agent: after its one click the saved route goes on (`resume`) | 1 |
| #345 | A row whose label only contains the asked name (34-76 s, now 2.3 s) | 1 |
| #346 | The browser's own sign-in box, from an address. The password is not saved, traced or shown to a model | 2 |
| #347 | Lists that go on over pages, "load more" and scrolling | 2 |
| #349 | Three kinds of answer taken from the wrong place on the page | 1 |
| #351 | Another question about a page the route already reaches | 1 |
| #350 | The cheapest, all under a limit, how many: chosen in code from the whole list | 2 |
| #352 | Links whose words do not name the thing, by their address | 1 |
| `compass/read-again` | Answers in headings, quotes and brackets; part of a word is no proof | 1 |
| `compass/for-each` | One reading task for many things in one call (`act_each`, `--each`) | 2 |
| `compass/only-changes` | An agent is told only what changed on the page it is on | 1 |
| #348 | Stands alone, from `main`: a site's crawl delay counted from the request it saw | found on the way |

### What the older sets say (the check against overfitting)

Sets 11 to 19 were replayed for free on the live sites. They were retired long ago and nothing was tuned on them tonight before the first replay.

| Repeats of sets 11-19 | Right with no model | Needed the model | Wrong |
|---|---:|---:|---:|
| #345 (636 repeats) | 461 | 169 | 6 |
| #351 (624 repeats) | 476 | 148 | 0 |

The six wrong were in three task families, and two of the three were already wrong on `main`. After #349 none are.

Sets 20 to 22 on `compass/read-again`: 91 of 99 with no model, 0 wrong. All 61 "related" tasks of sets 11 to 22 on #351: 15 with no model, 46 with a short read or one turn, 0 wrong.

**What this does not show.** Replays test repeats, not first visits, and once the failures of an old set have been read, that set is no longer blind. Any new claim needs a new blind set.

### Found on the way

| Found | Root cause | Whose | Result |
|---|---|---|---|
| "USH" accepted because the page said "Ushuaia" | the results had not loaded, and part of a word counted as proof | ours | refused, with a test |
| "Atlas tests" red on #341 and #345 | two timing tests on a slow runner. One showed a real fault: a site's crawl delay was counted from when we asked for a page, up to a second before the site saw it | ours | #348 |
| Repeats of some old families failing in the replay | the replay's stand-in quoted a line that holds the answer inside another word | test setup | fixed in `dev/ghost.py` |
| A list read as "all under a limit" needed the model for the next limit | "£20" in the task was not seen as the limit 20 | ours | fixed, with a test |

### Paid checks (all through the ledger)

| Check | Cost | Result |
|---|---:|---|
| Long lists on four real sites | $0.0728 | 32, 26, 11 and 117 rows, all right. Repeats still asked the model; causes fixed, not paid for again |
| Choosing from lists | $0.0415 | 4 of 4 right against the sites' HTML |
| The README's `act_each` example | $0.0167 | 5 of 5 right, one paid visit |

Tried and dropped: giving up sooner when a search lands on another page (about 1 s on 1 repeat in 70, and it would cut off slow redirects).

## 6. Worth doing, but needs more money

| What | Why | About |
|---|---|---:|
| A new blind set of 60 tasks, both tools | the only fair test of all of the above, first visits included. Needed before a release | $2 (sets 20 and 21 cost $2.01 and $1.77) |
| An agent doing 20 tasks with and without Compass | what it saves inside Claude Code has never been measured | not costed; Claude use, not OpenAI |
| `gpt-6.2-sol` against `gpt-6.1-sol` on 30 tasks | before changing the default | $0.50 (set 22, 30 tasks, cost $0.22 once) |
