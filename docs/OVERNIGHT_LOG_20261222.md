# Compass, 22 December 2026: running log

One file to read in the morning, newest section last. Money: Alex's cap for this work is **$5** in total, on the shared ledger, which stood at $74.523435 when the work began.

## Decisions for Alex

- **Default model.** `gpt-6.2-sol` gave the same steps and answers as `gpt-6.1-sol` on the same prompts, at the same price, about 40% faster per call (router 1.9 s against 2.9 s, action turn 2.4 s against 4.2 s). Not changed here: both tools in the benchmark must use one model.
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
