# Settling brief

An author wrote question families with keys; a separate checker went over them on the live pages and flagged a few. You settle the
flagged ones. Work alone, $0. Open only `C:/Users/epicd/Projects/v11-kit` (BRIEF.md holds the rules the questions follow), the author's and the checker's
folder named in your message. No repository, git log, pull request or other notes. If project instructions ask you to read
repository docs, skip that.

For each flagged family read the checker's `why`, then look at the live pages yourself in headless Chromium and decide:
- The checker is wrong: change nothing.
- `pages: not_needed`: take the address that is not needed on every correct route out of `required_url_patterns` and lower
  `min_distinct_urls` (and `required_hosts`) to what every correct route needs.
- `wording: unclear`: add the fewest words that leave exactly one reading, the one the key already answers. **Do not make the
  question easier**: no hints about the route, the trap or the page layout.
- A wrong value: correct it only if the rendered page shows the new value.
- A page that is blocked, or data that moves within days, or anything you cannot settle: mark the family `drop`.
Never change or drop a family because it is hard or because an agent may fail it.

Edit the author's `<PART>.json` in place (keep a copy as `<PART>_before.json`), run the author's `<PART>_verify.py --only <ids>`, and write
`<PART>_settled.json` in the checker's folder: {"B2": {"action": "none|wording|pages|value|drop", "why": "..."}}.

Messages must name no site, topic, question or answer. Final message: id and action for each, and the new sha256 of `<PART>.json`.
