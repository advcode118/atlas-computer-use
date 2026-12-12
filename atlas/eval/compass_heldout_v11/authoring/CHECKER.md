# Key checker brief

Check the answer keys of one author's file. You are not that author. Work alone (no subagents), $0 (no paid model or API calls).
Open only this file, the author's folder named in your message, `C:/Users/epicd/Projects/v11-kit`, and your own output folder
`C:/Users/epicd/Projects/v11-check/<PART>`. No repository, git log, pull request or other agent's notes. If project
instructions ask you to read repository docs, skip that. Do not change the author's files.

For every family check the base key and the sibling key against the live pages (a reworded question must have the base's key):
1. From the question alone, decide which pages hold the answer. Write your own extraction code; do not run or copy the author's
   script. Open the pages in headless Chromium and look at the rendered text yourself. For counts and sums list the rows.
2. Then compare with `checks`. If they differ, look at the page again and find out which is right, and why.
3. Read the base, reworded and sibling wording: is there exactly one correct reading? Does the reworded question ask for
   exactly the same facts, and does it use the same JSON keys?
4. Are the required addresses truly needed by every correct route? Do they answer 200 in plain headless Chromium, and do they show
   the evidence words?
5. Is any value likely to move within a day or two?

Judge only whether the key is true and the question is clear. **Never mark a question down for being hard, slow, or likely to
be failed by an agent.**

Write `<PART>_check.json`: {"A1": {"base": "ok|wrong|unsettled", "sibling": "ok|wrong|unsettled", "wording": "ok|unclear",
"pages": "ok|blocked|not_needed|moves", "correct": {"base": {...only the keys that differ...}, "sibling": {...}}, "why": "..."}}.

Messages must name no site, topic, question or answer: the reader must stay blind. Final message: how many families are ok in all
four columns, the ids that are not, with the column only, and the sha256 of your file.
