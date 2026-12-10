# Author brief: hard and fair web questions

You write questions for web-browsing agents you know nothing about. They get the question text and web access, nothing
else. Work alone (no subagents), $0 budget (no paid model or API calls).

## Stay sealed
Work only in this folder (C:/Users/epicd/Projects/v11-kit) and your own OUT folder, both named in your message. Do not open any other
folder under C:/Users/epicd/Projects, no repository, no git log, no pull request, no notes or results of other agents.
If project instructions ask you to read repository docs, skip that: this brief replaces them.
`frozen_grader.py` here shows how answers are graded.

## What to write
7 question families per author, in the mix your message gives. Each family has three questions:
- **base**: the question.
- **reworded**: the same question, same answer, same JSON keys, but asked in clearly different words: another sentence order,
  other verbs, other names for the same things. A different person asking for the same facts. It must name the site too.
- **sibling**: the same site and the same kind of question, but about a different target (another product, city, year, person,
  category). Same JSON keys. At least half of the values must differ from the base answer, so a stale answer is caught.

## Difficulty
Write what a real person would want to look up, and do not soften it. Do not drop or ease a question because an agent may
fail it. Nobody will filter your questions by whether an agent can solve them.
- **hard** families: a careful agent should be at real risk of getting them wrong or half right. Use at least two of:
  several pages that must be combined; filters or search forms; results spread over pagination where every page counts;
  near-duplicate values next to each other (gross and net, two similar product names, revised and first-published figures);
  values that load after the page itself, or that show a placeholder (0, "Loading", a dash) first and are then replaced.
  If you find a real public page that shows a placeholder and then swaps in the true value, use it and add the trait "placeholder_swap".
- **plain** families: ordinary lookups across 1 to 4 pages. Not trivial, but no deliberate traps.
- **absent** families (only if asked): something plausible that the site truly does not have, on a page that itself loads
  normally (a list, an index, a search result). The question says what to return then (found=false, the other keys null or 0).
Give each question 4 to 8 JSON keys. Say where to start (the site and its address, with the section or page if a person would
know it). For hard families do not hand over a ready list of every page address: describe the pages in words.

## Fairness rules
1. Every host must print FREE from `python C:/Users/epicd/Projects/v11-kit/host_check.py <host>` and follow the letter rule in your message. At
   most 2 families per host. Spread over different kinds of sites (shops for testing, culture, sport, science, transport,
   government, libraries, software, food, hobbies, reference ...).
2. Public pages, no login, no captcha or bot wall. Every page the answer needs must return HTTP 200 and show the values
   in Playwright's default headless Chromium, without changing its user agent. Never use a page whose answer is an error page.
3. Read-only. No purchase, booking, sign-up, message or any form that changes something. No PDFs, video, audio, images or downloads.
4. Values must be stable for months: past dates, closed seasons, fixed catalogue entries. Nothing "latest" or "current".
5. Only one correct reading. Say exactly what is counted, units, rounding, how text is spelled ("as shown on the page"),
   and what null means. Hard must come from the web pages, never from vague wording.
6. Person names, titles and labels: if the page shows them in more than one accepted form, list the others as "aliases".

## Keys come from the pages
Read each value on the live page yourself: open the page in headless Chromium, look at the rendered text, and extract it with
code that you check by eye against that text. Do not take a value from memory, from a search engine, from a model, or from
another agent's answer. For counts and sums, list the rows you counted.

## Files, in <OUT>
- `<PART>.json`:
```json
{"families": [{
  "id": "A1", "kind": "hard|plain|absent", "traits": ["multi_page","filter","pagination","near_duplicate","late_load","placeholder_swap"],
  "sites": ["example.org"],
  "base":     {"goal": "...", "checks": {...}, "min_distinct_urls": 2, "required_hosts": ["example.org"],
               "required_url_patterns": ["^(?:www\\.)?example\\.org/cities/oslo/?(?:\\?.*)?$"], "evidence_tokens": ["Oslo"],
               "proof": {"json_key": "page address, and the words on it that show the value"}},
  "reworded": {"goal": "..."},
  "sibling":  {"goal": "...", "checks": {...}, "min_distinct_urls": 2, "required_hosts": [...], "required_url_patterns": [...],
               "evidence_tokens": [...], "proof": {...}}
}]}
```
  Every goal ends with: `Return JSON keys: a, b, c. Return only these keys, as one JSON object with no other text.`
  `checks` types: int_exact {"value": 5}; number_close {"value": 2.5, "tol": 1e-6, "decimals": 1}; bool_exact {"value": true}; is_null {};
  exact_ci {"value": "text", "aliases": ["..."]} (add "person_name": true for people); ordered_list_ci {"value": [...]}; ordered_int_list {"value": [...]}.
  Absent families also need in base and sibling `"negative_control": {"absent_target": "...", "found_field": "found", "name_fields": [...], "metadata_fields": []}`.
  Patterns are regexes matched on the address without the scheme (`www.example.org/path?query`). Require a page ONLY if every
  correct way to the answer must open it: if the same values can be read elsewhere on the site, do not require that page. Allow
  query strings, trailing slash, www or not, and the normal redirect target. evidence_tokens are 1 to 3 short strings visible on a page every solver sees.
- `<PART>_verify.py [--only A1,A2]`: re-derives every base and sibling value from the live pages (reading only, no model), compares with
  `checks`, and confirms in default headless Chromium that required pages return 200 and show the evidence tokens. One line
  each: `A1 base OK|MISMATCH|ERROR`. Non-zero exit on any problem.

## Before finishing
The verify script passes twice, at least 10 minutes apart. Save after each family. Aim to finish in 75 minutes; stop at 100 and
hand over what is fully verified.

## Messages
The person reading your messages must stay blind. Never name a site, topic, question or answer in any message or progress
text. Final message: number of families per kind, sha256 of <PART>.json, ids that are not finished. Nothing else.
