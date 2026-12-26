# Compass, 22 December 2026: running log

One file to read in the morning, newest section last. Money: Alex's cap for this work is **$5** in total, on the shared ledger, which stood at $74.523435 when the work began.

## Decisions for Alex

- **Default model.** `gpt-6.2-sol` gave the same steps and answers as `gpt-6.1-sol` on the same prompts, at the same price, about 40% faster per call (router 1.9 s against 2.9 s, action turn 2.4 s against 4.2 s). Not changed here: both tools in the benchmark must use one model.
- **A looser rule for "sending is off" (#365).** With sending off, Compass used to stop 52 of 252 ordinary lookups because a search box or a menu "might send". It now stops what really sends, and 5 are stopped. Please read that PR yourself: it is the one change that makes a safety rule less strict.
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
| #353 | Answers in headings, quotes and brackets; part of a word is no proof | 1 |
| #354 | One reading task for many things in one call (`act_each`, `--each`) | 2 |
| #355 | An agent is told only what changed on the page it is on | 1 |
| #348 | Stands alone, from `main`: a site's crawl delay counted from the request it saw | found on the way |

### What the older sets say (the check against overfitting)

Sets 11 to 19 were replayed for free on the live sites. They were retired long ago and nothing was tuned on them tonight before the first replay.

| Repeats of sets 11-19 | Right with no model | Needed the model | Wrong |
|---|---:|---:|---:|
| #345 (636 repeats) | 461 | 169 | 6 |
| #351 (624 repeats) | 476 | 148 | 0 |

The six wrong were in three task families, and two of the three were already wrong on `main`. After #349 none are.

Sets 20 to 22 on #353: 91 of 99 with no model, 0 wrong. All 61 "related" tasks of sets 11 to 22 on #351: 15 with no model, 46 with a short read or one turn, 0 wrong.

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

## 6. Built between 05:00 and 10:00 (draft PRs, stacked on the ones above, none merged)

From here on the main method was to drive real sites Compass had never seen, as an agent does, save the route and ask for other values. That costs nothing and finds what local pages do not.

| PR | What it does | Track |
|---|---|---|
| #357 | A saved route carries over when the link, the result or the row looks different for the next thing. Also runs the CI tests in parallel (19 min, now 8) | 1 |
| #358 | "Tomorrow" is worked out on every run. It was replayed as the old date | 1 |
| #359 | Picks a day in a calendar that nothing can be typed into | 2 |
| #360 | Drop-downs the page draws itself | 2 |
| #361 | Date and time boxes made of parts, and other ways to write a time | 2 |
| #362 | Messages that vanish, code boxes, star ratings, boxes that only hear keys | 2 |
| #363 | Separate day, month and year boxes work for the next date too | 1 |
| #364 | Late suggestions and a false "that element is stale" | 1 |
| #365 | With sending off, stop only what sends: 52 of 252 lookups stopped, now 5 | 1 |
| #366 | Cookie walls, sign-in offers, closed side panels, dates drawn by a component (GitHub) | 1 |
| #367 | Both dates of a stay in one step, in any wording | 2 |
| #368 | A search for one place serves the next (Prague saved, then Budapest and Rome with no model), and never the wrong one | 1 |
| #369 | A site that answers late is waited for (Zoopla: 7 of 7 towns) | 1 |
| #370 | Says when a site is down or limits requests, and does not hold it against the saved route | 1 |
| #371 | Long and type-to-search lists 2 to 4 times faster | 1 |
| #372 | Reads the row under the year (or other heading) the task asks for | 1 |
| #373 | Looks a table up by row and column with no model | 2 |

### Faults found on the way, with their cause

| Found | Root cause | Whose | Result |
|---|---|---|---|
| **A 2027 question answered from the 2025 table** (GOV.UK bank holidays) | the heading over a table was never part of what an answer is known by, so the task's year was dropped | ours | #372. The date itself happened to be right; the evidence line was not |
| **"Tomorrow" replayed as an old date** | the date was saved as typed | ours | #358 |
| "Leeds" typed, a place in West Berkshire taken (Eventbrite) | suggestions for the last word were still showing | ours | #368 |
| An outage pushed good routes to the back | any failed repeat counted against the route | ours | #370 |
| Encyclopaedia Metallum repeats failing | Cloudflare error 1015, "You are being rate limited" | our test volume, not Compass | now named, and no model is paid to look at it |
| An option clicked in a long list was gone | half-shown rows are drawn again when moved into view, and the click waited for the old one | ours | #371: 2 of 96 failed under load, now 0 of 204 |
| Compound interest (set 20) needed the model again | #372 first took "Calculation for 6 years" for the name of a part of the page | ours, tonight | caught by the free replays, fixed in #372 with a test |
| Lint failed on #366 | one commit was split by hand and three pieces landed in the wrong place | ours, process | repaired; not to be done that way again |
| CI past its time limit | the suite had grown | test setup | #357 |

### Real sites

Saved once, then asked for other values with no model. Every answer below was read back from the page; the bank holidays were also compared with GOV.UK's own data feed.

| Site | Saved for | Then right for | Time each |
|---|---|---|---|
| GOV.UK bank holidays | summer 2027, Scotland | 4 other holiday, year and nation mixes; 2 that the table does not have were not answered | 1.5 s |
| GOV.UK minimum wage | 18 to 20, 2024-25 | 5 other ages and years; 1 that does not exist was not answered | 1.0 s |
| Met Office sunset | York | Exeter, Aberdeen | 3.7 s |
| Docker Hub pulls | nginx | redis, postgres, mysql, couchbase | 8 s |
| Zoopla | Bristol | 7 towns | 4.5 s |
| Goodreads rating | Dune | 5 books (one needed a second try) | about 5 s |
| Hostelworld | Prague | Budapest, Rome; Lisbon with one click | not timed |

Refuse this browser, or show a human check, and are left alone: eBay, Argos, Royal Mail, Tesco, IMDb, Stack Overflow, DuckDuckGo search, Skyscanner, Trip.com, Decathlon, Premier Inn, OpenTable, and the result pages of Booking.com and Trainline.

### Free replays after these changes

| On | Sets | With no model | Wrong |
|---|---|---:|---:|
| #366 | 13, 14, 17, 20-22 | 268 of 324 | 0 |
| #367 | 11, 12, 16, 20-22 | 287 of 331 | 0 |
| #368 | 13, 14, 17, 20-22 | 261 of 317 | 0 |
| #369 | 11, 12, 16, 20-22 | 282 of 328 | 0 |
| #371 | 13, 15, 20-22 | 213 of 254 | 0 |
| #373 (the top) | 11-14, 16, 17, 20-22 | 463 of 556 | 0 |

Whole test suite on #373: only the 2 known failures, which need Linux `strace`.

Still open: the small calculator in set 12 (`s2_basic_calc`) sometimes shows nothing after Calculate, and the repeat then needs the model (2 of 9 tries at the end, and in earlier runs too). Cause not found yet.

**What has not been checked.** Nothing built after about 05:00 has been run with the paid model on first visits. I tried four tasks at the end; the $5 cap stopped them, because every call first sets aside its worst case (about $0.07). That cost $0.034 and gave no answer. The blind set below is the check to do before a release.

Tried and dropped: shorter footers for agents (2% fewer characters), and merging an option with the button inside it (it could break saved names).

Spend in total: **$4.94 of $5**.

## 7. Worth doing, but needs more money

| What | Why | About |
|---|---|---:|
| A new blind set of 60 tasks, both tools | the only fair test of all of the above, first visits included. Needed before a release | $2 (sets 20 and 21 cost $2.01 and $1.77) |
| An agent doing 20 tasks with and without Compass | what it saves inside Claude Code has never been measured | not costed; Claude use, not OpenAI |
| `gpt-6.2-sol` against `gpt-6.1-sol` on 30 tasks | before changing the default | $0.50 (set 22, 30 tasks, cost $0.22 once) |

## 8. After set 23 (22 December, daytime; branch `compass/after-set-23`)

Blind set 23 ran once per tool ($1.82 of the $2 approved): 59 of 60 right, repeats 2.47x faster than Browser Use against a bar of 3x. See `benchmarks/actions_v1/RESULTS.md`. What the traces showed, and what was changed:

| Found | Cause | Now |
|---|---|---|
| The wrong answer: seven plant families for one oak | a filter menu headed "Family" was read as a fact about the plant | things to choose from (filter links, boxes, buttons) are no fact |
| Painting dates needed the model on every repeat | results come up within the page, and several lines say "Date made:" | the date is read in the card of the painting named; two cards that disagree say nothing |
| Climate tables needed it for every other month | the table says "Jan", the task January | months and weekdays match their short forms |
| Unit converter: started afresh for each unit | the box is called "furlong", the task says "furlongs" | the box is chosen by the unit named |
| Dog groups | the page writes "Hound Group »" | signs at the ends no longer hide where an answer stands |
| Due dates: a possible wrong answer, seen in a replay only | "28" stood in the result's address though nobody had set it | a number that only turns up in an address steers nothing |

**These fixes have had no paid run.** In free replays of set 23, 34 of 44 repeats finish on saved steps; in the paid run 20 of 44 did.

The first full test run on them failed six tests: the card rule also fired on pages about one thing, and offers under a box counted as results. Both were narrowed (`66fc93fd`).

### Checks on `66fc93fd` (finished 12:45)

- **Whole test suite: finished.** 1,821 passed, 1 skipped, and only the 2 known failures, which need Linux `strace` (`tests/test_offline_baseline.py`). `ruff check .` passes.
- **Free replays, right with no model:** set 11: 62 of 72, 12: 81 of 95, 13: 70 of 86, 14: 63 of 78, 16: 50 of 59, 20: 37 of 39, 21: 30 of 36, 22: 22 of 24, 17: 42 of 57, 23: 34 of 49. In total 491 of 595, no wrong answer.

## 9. Blind agent set 4 and what comes before it (23 December, evening; branch `compass/round-43`, PR #392)

**Finished**

- **Damage check on `main` (`2faf476d`), done again after the computer slept from 19:33 to 22:51:** ten older sets, 592 repeats: 482 right with no model, 110 needed the model, 0 wrong. Whole test suite: only the 2 known failures, which need Linux `strace`.
- **A fresh review of #391** found 12 ways to a confident wrong answer (another currency, "BCP 793" for "RFC 793", "did you mean" pages, two boxes with the same number, and so on). All are fixed in #392 and are tests now (`tests/test_compass_other_things.py`).
- **Two more fresh reviews, of #392 itself,** found 13 further ways to a wrong answer (where for when, km to miles for miles to km, kg for lb, "0 results" with popular items below, a price crossed out in a sale, a list in another order), 6 needless refusals, and 11 faults in `see` and `watch`. Fixed, and tests now. Left: "150 lb" and "68 in" given in one task still start afresh, as on `main`.
- **What the stricter rules cost in reuse** (free replays on `e178d9f8`): nothing to speak of. Ten sets: 488 of 595 with no model, 0 wrong. Agent set 2: 23 of 48 starts. Agent set 3: 33 of 48, the same as before them on the same day.
- **Two new abilities in #392:** an agent can ask for a picture of the page (`see`), and `compass watch` says when an answer changes.
- **The ten blanks of sets 20 and 21** are now called what they are: a gap in Compass (`benchmarks/actions_v1/RESULTS.md`).

**How to go on from here if the computer sleeps**

1. Done: #392 is merged and `main` is frozen for set 4 at `297420ad`.
2. Freeze `main`, and only then have the tasks of set 4 written, by an author who has not seen this repository. Push `PREREG_blind4.md` and the tasks before any run.
3. Compass first, then Playwright MCP, `--cap 1.0` each, with nothing else running. **If a sleep cuts a paid run, don't quietly run it again:** write it down as interrupted, and say in the results what was run again and why.
4. Spent before set 4: $89.30 of the $100 on the shared ledger (`~/.cu-optimisation/openai-spend-compass-v1.json`). At least $4 stays unspent after set 4.

Not to be done without Alex: a release, PyPI, the website, the old trace files.

**What a more ordinary browser would cost** (free, ten ordinary sites, three visits each, the four ways in turn; mean of the medians, seconds to open and read a page): as now 0.99, with images 1.02, with Chrome's current headless mode 1.09, with both 1.07. Whether to make that the default is Alex's choice. Not tried on any site that shows a check.

**Blind agent set 4 is done (24 Dec, 01:16 to 01:24).** Compass 59 of 60 right, Playwright MCP 54; Compass cost 1.38x and took 1.29x as long. Reuse 17 of 48 at the first call. The largest piece of Compass's time is `act_start` handing over a page, 5.0 s a call. See `benchmarks/agent_v1/RESULTS_blind4.md`. Ledger after it: $90.19 of $100.

## 10. Bolder speed experiments (24 Dec)

Where the time of a repeat goes, blind set 23 (48 right repeats, mean 6.2 s, Browser Use 15.1 s): 37% in the 13 that ran saved steps and then needed a repair (8.5 s each), 22% in the 9 that started from scratch (7.3 s), 17% in the 6 put together from pieces (8.6 s), 15% in the 14 that needed no model (3.2 s), 8% in the 6 where only the route was chosen by a model (3.8 s). By activity: the pages 40%, choosing the route 15%, the model at the wheel and reading the rest. If every repeat needed no model: 4.7x as fast as Browser Use. If its page time halved as well: about 8x.

An opened page (10 sites, quiet computer): the site's answer 0.12 s, the document there after 0.41 s, `act_start` as a whole 1.11 s. So 0.7 s of 1.1 s is Compass.

| Experiment | Rule set before | Result |
|---|---|---|
| Keep scripts, styles and images between tasks | Keep if later visits are at least 15% faster | Dropped: 1.34 s with it, 1.11 s before |
| Replay on the page without its scripts | Keep if at least 40% of the repeats that need no model also give the same answer that way, in at most half the time, none wrong | Dropped (branch `compass/plain-pages`). Where it works it is 4 times as fast (0.65 s against 2.4 s), but it is only safe where the page's scripts fetch no data of their own: 8 of 34 repeats, 2 sites of 11 |
| Load pages as an ordinary browser does (images, Chrome's current headless mode; branch `compass/normal-browser`) | Default if more right answers, or as many at no more than 5% extra time | Not the default. Sets 23, 21, 22 and 17: 126 right against 123, all of the difference in one family that varies by itself, none wrong either way, about 13% slower. `--browser chrome` still gives the current headless mode. Not tried on any site that shows a check |
| Take the answer from the words the agent looks for, to save its `act_done` turn | Keep if it fits a good part of the recorded tasks | Dropped: 7 of 172 |
| Tell an agent less of each page: no links that have nothing to do with the task, a short list of other buttons, "what changed" more often | Keep if at least 10% less to read and at most 1% of the elements used are lost (agent sets 2 to 4 as recorded, 330 elements used) | Dropped: at the most 9.4%, with 3 of the 330 lost; 6.4% with none lost |
| Let the model read the page while a replay still waits for its answer line, used only if the final request is the same to the letter | Keep if repeats get 5% faster | Dropped before building: only 63 of about 990 free repeats end that way (about 0.1 s each on average); in blind set 23 it was 13 of 48 |
| Hand a page to the agent as soon as its words stand still, load on while it thinks; leave a page early in a replay (#393, first version) | No wrong answer, no weaker rule | Dropped after review: 0.8 s a task faster, but a click could reach another element, and a page left early lost state the next one needed (verified wrong answers) |
| Offer one-page questions without steps to the model that chooses a route; skip a 1.5 s wait on related questions; use amounts and dates in an address as gaps (#399, first two versions) | No wrong answer, no weaker rule | Dropped after two reviews: the wrong column read, an old value read, 3 nights booked when 5 were asked for |
| A quick call that only reads the page, for one-page questions | Keep if clearly faster | Dropped: about 0.5 s on about a tenth of the repeats |
| Block what a page deletes or cancels by itself after a yes (#398) | A real order must never be left half done | Parked: it can leave a real order half done. The fault stays open |

What an agent pays more for with Compass (set 4, a task): about 860 new tokens a turn after the first against 420 with Playwright MCP, whose agent searches a page it is not shown. Shorter pages do not close that; saved steps that already fit at the first call do (17 of 48 in set 4).

**Old set 23 again, everything live, on `main` of 24 Dec with an idea that was taken out afterwards** (`results/dev23main_compass_1224_112631`; the set was seen before, so this is development data and no claim): 60 of 60 right, repeats 4.7 s on average against 6.1 s on 22 Dec. Browser Use took 15.0 s on the same repeats that day. Whether repeats are 3 times as fast is decided by the next fresh blind set.

**A fault found on the way, in 1.2.0 too:** a form that already shows a day, a room or a number of guests, where only the name was typed. A repeat for another day sent the old one and was called verified. Fixed in #399; see `RELEASE_NEXT.md`.

## 11. After blind set 24 (24 Dec)

Set 24: repeats 2.08 times as fast as Browser Use, 3 wrong answers of 42 (`benchmarks/actions_v1/RESULTS.md`). The nine repeats without a model were 5.5 times as fast, the twenty with one 1.6 times. So the work since then is about two things: no wrong answer, and more repeats that need no model.

| Change | Rule set before | Result |
|---|---|---|
| Run saved steps that only read ahead of the model, on sites that post something just by being opened; close the window after any unknown post that was held back (#402, full version) | Keep if at least as many repeats need no model, none wrong | Dropped: 47 of 96 against 56. Only the stricter part was merged: addresses that act are not opened by frames or redirects meanwhile |
| Three causes of a wrong or missing number, among them one that still counts up (#403) | Keep if sets 20 to 23 lose nothing and none is wrong | Kept: 123 right and 25 to the model either way, 0 wrong, 0.03 s slower |
| The answer has to be that of the one the task names (#405) | No wrong answer on the reviewers' pages, no more than a few repeats lost | Kept. Sent back three times by Opus (8 kinds of page wrong at first), then by Astra (two rounds) and Neon (five) together with #407. No repeat lost on sets 21 and 23 |
| Saved steps fit more pages (#407) | No wrong answer (no speed rule was set beforehand) | Kept in a smaller form. Free replays: 30 of 36, 34 of 49 and 26 of 44 repeats without a model on sets 21, 23 and 24 (main: 30, 34, 18), none wrong. Taken out in the reviews, because each answered wrongly on some page: picking a link by itself, clicking once more when a click seemed to do nothing, reading cards drawn with other classes, guessing which row "in July" names, taking "mean daily maximum" for no superlative (that one won 3 repeats on set 24) |
| Wait for the offers of a search box, at most 0.4 s (#407) | No wrong answer (no speed rule was set beforehand) | Found on set 24's climate site: the search only works 0.3 s after the last key, and Compass was faster than that. All five repeats there now reach the right page in 1 to 3 s. One needs no model; the others ask it to read the answer, because the task says "maximum" |
| What a form already shows becomes a step; dates in month calendars (#406) | No wrong answer, nothing sent with an old value | Dropped. 1,384 lines, about 5 repeats, and each of three reviews found new wrong answers (the last one seven) |
| The same with one sentence in the first-visit prompt (#409): "give every value the task names a step of its own" | At least 4 more of 14 repeats without a model, no wrong answer, first visits at most 5% dearer | Dropped: 2 more, both only at some hours of the day, for 103 lines. A paid try ($0.38, 17 tasks, all right) showed that the model obeys the sentence |
| Block adverts and trackers | Keep if pages with adverts open at least 15% faster | Dropped twice: own list 8.5% faster (51 sites), EasyList and EasyPrivacy 6.5% faster (60 sites, 2.24 s to 2.10 s; three rounds each, quiet computer). Nothing went missing. A first test that said more was unfair (one round, always the same order) and does not count |

## 12. After blind set 25 (25 Dec)

Set 25: repeats 2.29 times as fast as Browser Use, one wrong answer of 60 (`benchmarks/actions_v1/RESULTS.md`). 14 of 44 repeats needed no model, as many as in set 23: what was built for the sites of one set did not carry over to the next. Half of a repeat's time is the model answering (4.0 s of 7.9 s), so fewer and shorter calls are the lever.

Rule set before each change below: no wrong answer on the free replays of sets 21, 23, 24 and 25, no repeat lost on any of them. These sets have been seen, so this is development data and no claim.

| Change | Result |
|---|---|
| The answer has to stand under the words of the task it stood under when learned ("Grand Final" over one of a season's matches) | Kept: the wrong answer of set 25 is gone, no repeat lost |
| A search that opens its only hit at once: the click on the result is not needed, also where the page's address has only a number | Dropped after review: it helped one site of set 25 and none of the other 129 repeats, and pages were found where it read another thing's page |
| A detail that steers no step may be missing from a reworded task ("in England") | Dropped after review, for the same reasons |
| Short weekday names ("Tue," on one page, "Sun," on the next); "Your BMI is in the overweight category" right under "Your BMI is 25.9" is not a second answer | Kept |
| "9th of Av" on one page, "3rd of Tevet" on the next | Dropped after review: dates of the usual calendar were read already, so it served one site, and a page was found where it read the wrong day |
| "VT" on the page for "Vermont" in the task | Dropped: no repeat saved a call |

Together: set 25 17 repeats without a model instead of 11 (four more sites' values were also written down for the replay, which is part of that), sets 21, 23 and 24 the same as before (30, 34, 26), none wrong. In set 23 the unit converter's four repeats needed the model in the last run and not in a second run minutes later, on the old code and the new alike.

## 13. A repeat trusts the page less, and still waits as long (25 Dec)

Two reviewers went through the whole package. The first found that an exact repeat took it for granted that the page still meant the same: on small local pages it gave the price of another page of the site, the revenue of another year, the price of another product once the one asked for was gone, and the branch that used to have the highest sales, each without a model call. The blind sets hardly show this: their repeats come minutes after the first visit. Fixed in #412 (`tests/test_compass_true_repeats.py`). Free replays of sets 21, 23, 24 and 25: no repeat lost, none wrong.

Then shorter waits were tried. The rule set beforehand: no repeat lost on those sets, none wrong, and a lower mean time on each set. They passed it: 103 repeats without a model took 3.56 s instead of 3.82 s, one run each. The second reviewer then built pages that finish late, and all but one of the shorter waits gave a wrong answer there without a model call, where the present code is right:

| Change | Result |
|---|---|
| 60 ms of quiet instead of 250 after a click whose outcome is known | Dropped: read "$100" before a script put "$72" there |
| A route without steps comes to rest once, not twice | Dropped: the same |
| A list that is all in view is not scrolled and watched; its first page is read at once | Dropped: gave two rows of four |
| 0.8 s instead of 1.5 s for the answer to show when nothing is loading | Dropped: read "0" before it counted up to 142 |
| No helper processes for lookups when a browser task starts | Kept |

What this says about the rule: the sets are no test of a wait. Their sites answered fast on the day. A shorter wait needs pages made to be late.

## 14. A faster model call on repeats (25 Dec)

Half of a repeat's time on set 25 was the model. Rules set before any of this was run, on the 85 calls that chose a saved route in sets 24 and 25 (each call sent to every variant, in turn, on a quiet computer):

- **A smaller model or no reasoning for choosing the route** (`gpt-6-luna`, or `gpt-6.2-sol` without reasoning, instead of `gpt-6.2-sol` at low effort): keep if its mean time is at most 60% of the present one, it never picks a wrong route or value where the present one is right (differences read by hand), and it misses at most 5% of the routes that fit.
- **If it is fast but not that exact:** it may only guess. The saved steps that only read start on its guess, and count only once the present model has said the same. Keep if it says the same in at least 80% of the calls.
- **The provider's faster paid tiers** (2 and 3 times the price): measured only. They would have to be used for Browser Use as well, or be named wherever a number is given.

The three variants above, 85 calls each, mean time of a call (29 for the paid tiers):

| Variant | Time | Result |
|---|---|---|
| `gpt-6.2-sol`, low effort (now) | 1.93 s | |
| `gpt-6-luna`, no reasoning | 1.28 s (66%) | Dropped: not fast enough by the rule, and it chose differently in some calls. As a guesser it would save 0.6 s of a repeat at the most, since the page opens during that call anyway |
| `gpt-6-luna`, low effort | 1.55 s (80%) | Dropped |
| `gpt-6.2-sol`, tiers fast and ultrafast | 1.49 s, 1.47 s | Not used: Browser Use would gain as much |

Where those seconds go (34 calls, read as they came in): the first word comes after 0.7 s, and there is no hidden reasoning at low effort. The rest, 1.0 s of 1.7 s for a route and 1.4 s of 2.1 s for a turn, is the model writing 60 to 100 tokens, many of them empty fields and long ids.

- **Shorter replies, same model:** numbers instead of ids, values without their names, `null` instead of an empty table, one line. Rule set beforehand: on the recorded calls of sets 24 and 25 (85 routes, 64 turns, 14 readings) each kind of call takes at least 15% less time; differences are read by hand, and there are no more wrong ones than when the present form is asked twice.

| Kind of call | Present form (asked again beside it) | First version: numbers, no names, no empty table | Second version: also only the fields that apply |
|---|---|---|---|
| Choose a route (85) | 1.73 s and 1.68 s, 52 tokens | 1.46 s (-15%), 30 tokens | 1.32 s (-21%), 24 tokens |
| A turn (64) | 2.36 s and 2.35 s, 105 tokens | 2.10 s (-12%), 86 tokens | 2.00 s (-15%), 71 tokens |
| Read the result (14) | 1.62 s and 1.68 s, 54 tokens | 1.50 s (-8%), 37 tokens | 1.46 s (-13%), 29 tokens |

Kept: the second version. Reading stays 2 points under the rule; it is kept all the same because it uses the same form as a turn, and its 14 answers are the same ones. Routes: 6 of 85 choices differ (1 when the present form is asked twice), none of them a wrong route or value. Turns: 8 of 64 differ in what is done or answered (7 when asked twice), all 22 results the same but for "Per Night" after a price, none wrong.

**The spend file slowed every measured call down.** It held all 27,000 calls and was read and written twice for each new one: 0.25 s a call by now. Both tools of the blind sets paid it for every call (set 25: about 0.4 s of a repeat of Compass, and more for Browser Use, which makes more calls), so without it the ratio would have been slightly lower, not higher. The calls now stand in a file of their own that is only added to: 0.006 s.

- **Reading early.** After the last step Compass watches the page for the answer line, for up to 1.5 s in a repeat and 4 s in a first visit, and only then asks the model to read it. In slow repeats of set 25 the page had by then stood still for 1.6 to 1.9 s. The question can go out after 0.25 s of standing still, while the page is watched on. The reply counts only if the page is the same to the letter when the watching ends; otherwise the question is asked again as before, and the first one is paid for nothing (about $0.001, at most two a run). Rule set beforehand, on the replays of sets 21, 23, 24 and 25: no wrong answer, no repeat lost, and at least 0.8 s less in runs where the model reads the page, with at most a third of the early questions wasted.

Measured without spending anything: the recorded steps of the four sets on the live sites, with a stand-in that takes 1.46 s to read (the mean of the shorter form), early reading on and off at the same moment.

| Set | Repeats in which the page is read | Asked early, used / wasted | Time saved in them, mean |
|---|---|---|---|
| 21 | 3 | 3 / 0 | 1.38 s |
| 23 | 3 | 3 / 0 | 1.00 s |
| 24 | 6 | 2 / 2 | 0.15 s |
| 25 | 5 | 5 / 0 | 1.23 s |
| All | 17 | 13 / 2 | 0.83 s |

Kept: 0.83 s (rule: 0.8), 13% wasted (rule: a third at most), every answer the same with and without it, no repeat lost. In four of the set 24 repeats there was nothing to wait for, so nothing to save. A repeat whose saved answer line comes later than the pause of 0.25 s now pays for a question it does not need, though it still waits for nothing: 2 questions in about 160 repeats.

## 15. More repeats without a full new run (25 Dec, PRs #416 and #417)

Practice runs on set 25, which had been seen, so no claim. Browser Use is the recorded run of that set (16.80 s a repeat).

| Code | Right | Repeats, mean | Median | p90 | Without page loading | Against Browser Use |
|---|---|---|---|---|---|---|
| After #415 | - | 7.02 s | - | - | - | 2.4x |
| #416 | 59 of 60 | 6.43 s | 5.67 s | 9.27 s | 5.45 s | 2.6x |

By number of model calls: none 4.2 s (15 repeats), one 5.1 s (13), two 6.2 s (9), three 8.4 s (4). Two repeats that began again from the start took 29.7 s and 18.9 s; without them the mean is about 5.6 s. The wrong one is a tide height (2.261 for 2.26).

- **Rules that went out again.** Two independent reviews of #416 found 12 ways to a wrong answer or a wrong booking, all in new rules of this branch, none on `main`. Out: values known by their order on the page, two-letter values, a labelled number under a heading, a site's own letter code for the thing searched. Stricter: amounts with a unit, and the code of an option chosen in a list. Lesson: each new kind of blank needs a review that tries to break it before its speed is worth measuring.
- **A fault that was on `main`.** A row with several numbers before the answer could be known by a year that stands in more than three lines: the attendance of the wrong 1956 Grand Final. Such a year no longer counts as naming the row.
- **Shorter waits after a step: dropped again.** Nearly all of a saved step's time is the wait for the page to be quiet (a fill 0.21 to 0.25 s, a click 0.38 s). An earlier try read an old price on late pages; the narrow version would gain about 4%.
- **An extra number in the task: tried and dropped (#417).** "A man of 40, 185 centimetres tall, 104 kilograms" is refused by the route learned with "178 cm" and "82 kg", as it says a number the route does not know. Tried: run the saved steps and leave the last word to the model. On the live NHS page 3 model calls for 8, 17.1 s for 19.4 s (one run each). An independent review then got wrong answers out of it: with "put 3 jars in the basket" the saved press on "Add" came first and the model added 3 more (4 jars), and a route learned that way pressed "Work out" twice and could read the first result. It would have helped 1 of 44 repeats, about 0.2 s on the mean.
- **Kept of it:** "185 centimetres" is a number with a unit, like "185 cm". Units were only known up to 8 letters, and longer ones made the route refuse the value.

## 16. Blind set 26, harder tasks, and routes that are changed (25 Dec, PRs #418 to #422)

- **Blind set 26 (#418): missed again.** 58 of 60 right against 60, repeats 1.80x faster and 2.7x cheaper. The seen set 25 had said 2.6x: a seen set does not predict a fresh one.
- **#419** fixed three general faults it showed: amounts over 999 as blanks, long pages cut before the answer, and a guessed line such as "{answer} Editor" that read a job for a name.
- **Harder tasks.** Over sets 19 to 26 the hardest quarter was 2.2x faster, and not faster at all where Compass needed 4 or more model calls. So hard set 1 was made (#420, 40 tasks of 6 or more actions): 35 of 40 right against 40, repeats 1.44x faster and 1.6x cheaper.
- **Two causes, both worked on in #421.** Compass could not give an answer that has to be worked out (all 5 wrong answers); now the model names the values and code does the sum, also on repeats. And one step that differs used to throw away the rest of a saved route; now one short model call says which steps change, and the rest runs.
- **Practice after it, on sets already seen (no claim).** Hard set 1: 37 of 40, none wrong, repeats 15.7 s for 17.0 s and $0.59 for $1.03. The three without an answer were right when run once more after a fix. Set 26: 60 of 60, repeats 8.2 s for 9.9 s and $0.36 for $0.61, which is 2.2x faster and 4.6x cheaper than Browser Use on the same tasks.
- **Not done: shorter waits between changed steps.** About 2 of 13 s could go, but nothing then checks that a filter was applied before the next step.
- **What the reviews of it cost and found.** Four independent reviews found 33 ways to a wrong or doubled result, all in new rules but one, and all are fixed but two known limits (see #421). The stricter rules took most of the first speed gain back: with them hard set 1 gave 40 of 40 right and repeats of 16.8 s, against 15.7 s before.
- **An old fault (#422).** "The cheese with the most calcium" was repeated by opening the same cheese, also when another one led the list by then. The page a pick was made from is now remembered, and on another page the model looks again.

## 17. Blind set 27, and what makes "the same job again" quick (25 and 26 Dec, PRs #423 to #429 and after)

- **Blind set 27 (#423), half of it hard: failed.** 43 of 46 right, none wrong, 3 without an answer; repeats 0.99x as fast as Browser Use and 1.5x cheaper. Over the eight sets with fresh tasks: 2.1x faster, 2.96x cheaper, 95.1% as many right.
- **The same job again** is another matter than the same kind of job with other values. Counted afterwards over sets 24 to 27 and hard set 1, so no claim: 42 of 51 exact repeats ran without a model. Browser Use did 48 of the 51: over those, the 39 without a model took 5.3 s on average for its 20.0 s (3.7x), and all 48 took 8.9 s for 21.8 s (2.5x).
- **Of the nine others**, one was a calendar that is always open and was read as the wrong month, two were sums that are never repeated without the model.
- **Dropped: going straight to the last address (#425).** The address can be right when it is learned and wrong later, and trying it out sent a form that nobody had approved. About 9% faster was not worth that.
- **Dropped: old sites with framesets (#426).** A frame that is still loading was not noticed, which gave a wrong answer called verified.
- **Dropped: both of these (#427).** Reviews by Astra (GPT-6.3) got wrong answers out of the sums (values of another task on the same page, another row that had become the longest, a fee that was crossed out since) and out of the calendars (another calendar's day, the month in a line of text, a day whose click placed an order). Such tasks go on using the model.
- **Dropped: a stricter guard on picks (#424)**, for tasks such as "the account paying over 8%", where another account may pay that by now, **and a check of whose answer an exact repeat reads (#428).** Both close a real hole on `main`. But both make a route be learned again more often, and in six reviews that opened new ways to a wrong answer which `main` does not have. The holes stay open and known: a pick whose wording says nothing of a comparison is repeated as it was, and with Boston's fee gone from a page, Chicago's in a card below it can be taken.
- **Dropped after 15 reviews: a line that fits two values is read, not guessed (#429).** When the model names the line to come ("Fee: {answer}") and the page has two such lines, one of which stood on the page before, `main` takes the other one. Reading the page instead gave wrong answers in cases where `main` gives the right one: a page that changes while it is read, a clock on the page that makes every reading count as out of date. The fault stays open and known.
- **Dropped with it: declining to compare unclear amounts** ("($120)", "120-", "5% –9%"), and what that needed: not judging a list by its last page, and not repeating what the model picked by hand. Each time code declined, something else took over that was worse than comparing: an answer from the last page of a list, a page opened twice, a session that refused every next question. "($120)" is still compared as 120.
- **Dropped as well: "-$120" is less than "$25" (#431).** The minus stands before the currency sign, and the comparison reads 120, so "the account with the lowest balance" can come out wrong. But a bank statement writes what was spent as "-$150", and there "the largest expense" comes out right because the minus is not read. The column does not say which of the two it is, and saved ways would have changed their answer without a word. My own check with 150,000 made-up lists found nothing worse than before, because it took the first reading for granted and had no cells with two numbers ("-$0.01 (-4.2%)"); the review found both.
- **Also found, not changed:** a loop variable overwrites the task's key while a route is saved, so a first repeat is looked up by its wording and not by its key. That is harmless and keeps the stricter checks on for that repeat.

## 18. Two speed changes tried and dropped (26 Dec)

- **Dropped: a changed route runs further per model turn** (branch `compass/further`, no PR). When one step of the saved route did not fit the new task, the model put that step right and the rest went on. The rule was written down and pushed before the run (402908d0): hard set 1 once more, seen tasks, 24 repeats with other values or words; kept only with no wrong answer, at least 23 right, at most 17.3 s and 3.9 model calls each. Before it: 24 right, 19.2 s, 4.83 calls. With it: 24 right, 17.6 s, 4.29 calls. Both limits missed. First visits, which it hardly touches, were 14% faster in the same run (20.1 s for 23.4 s), so not even the 1.6 s is certain. $1.08.
- **Dropped: shorter waits on pages that look blank but are not** (branch `compass/noisy-waits`, no PR). It cut the painting search on an old site made of frames from 13.8 s to 9.1 s, helped no other site, and needed 38 lines of conditions. The athletics site it was meant for does not lose its time by waiting: its five dropdowns take 1.7 s each.

## 19. A clean install, and where the time of a hard repeat goes (26 Dec)

- Hard set 1, 24 repeats with other values or words, 17.6 s each: the model 8.9 s, clicking and waiting 6.9 s, the rest 1.8 s. Tried live on the hiking site, one of the slowest: after a click Compass goes on about 0.3 s after the page has stopped changing, as it should. The rest is the site drawing its page. There is nothing left to save there without reading pages before they are ready.
- **Lesson of #424 to #429:** a rule that makes code decline hands the work to a path that is tested less. And a check against made-up data only finds what its maker thought of: have somebody else look for the cases.
- **Kept: what a new user runs into (#432).** Neon (Gemini 4) installed Compass from its wheel into an empty environment and followed the README word for word. It found a crash on a plain install, key errors that were hidden, raw browser logs as messages, and two things the README promised that did not work.
- The README counted only the first two agent tests ("about as long on average"). With all four it is 236 against 227 of 240 right, 1.4 to 1.7 times the cost, and 1.3 times the time in the last two.
