# Compass heldout_v7 blind-run failure analysis

Artifacts inspected: `compass.jsonl`, `compass.log`, per-task traces/receipts/generated scripts under `compass_work/00-openai_gpt-6.1-sol-20261209T183855177657Z/`, `eval/compass_heldout_v7/compass_heldout_v7.json`, and the browser_use/playwright_mcp rows in this directory. No live site or paid API was used. I also used `eval/compass/replay_offline.py`, which performs no network/model calls.

Cold Compass result: 5/24 pass, 2 false accepts, 17 abstains. Baselines were each 13/24 pass but also had many false accepts (browser_use 8, playwright_mcp 9), so a baseline false accept is evidence of suite ambiguity, not evidence of correctness.

## Per-task failures

Abbreviations: BU = browser_use, PMCP = playwright_mcp, FA-risk = risk that the proposed Compass fix increases false accepts.

| task | outcome | where stopped | concrete trace reason | fault | fix / FA-risk |
|---|---|---|---|---|---|
| S1_census_apportionment_2020_table | abstain | leaf execution / recovery | `Page.goto: Download is starting` for `apportionment.csv`; a later fetch attempt was rejected: `unaudited network/browser-control channel not allowed: request`; final audit had `field 'status' value '200' is not verbatim ... in a recorded download` | OURS. The crawler records this as a `text/csv` document, but there is no audited way for a direct CSV `start_url` to read the full body. BU/PMCP were false accepts, not passes. | STRUCTURAL: audited direct-document/download extraction (`atlas/rt.py::download_file` or a new `download_url`, plus writer/planner prompt). FA-risk low if only Atlas-measured bytes ground values. |
| S2_ons_mid2024_population_overview | abstain | compute | `re_extract pattern did not match`; repairs then hit `re_extract unanchored variable-width quantifier overlaps the pattern prefix`, `re_extract repeat count exceeds safety limit`, and `only direct calls to allowlisted functions are allowed` | OURS. The leaf text existed (`overview-text` compute was ok), but the DSL/planner repair loop could not express the extraction. | EASY: improve compute repair guidance and/or add a small safe anchored-extraction helper in `atlas/compass/compute.py`; do not simply relax regex safety. FA-risk low. |
| S3_abs_jun2024_state_population_table | false accept | finish completed | Compass returned `state_territory_row_count: 8`; saved leaf rows contain eight non-Australia rows: NSW, Vic, Qld, SA, WA, Tas, NT, ACT. Key expects 7. | EXTERNAL: answer key/goal inconsistency or drift. BU and PMCP false-accepted the same way. The goal only says to exclude Australia “for regional extrema”, not for the row count. | EASY suite fix, not Compass: correct/clarify key. No Compass change; no FA-risk. |
| S4_nist_codata_constant_facts | abstain | leaf execution/verify | First failure `RuntimeError: Requested CODATA adjustment not present`; verbatim retry: `raw_text omits the 13 leading spaces on the title line`; later `No constant data rows found` and `field 'lines' item 0 is empty` | OURS. Generated scripts repeatedly call `read_pre_lines(page, "pre")` as if it returned a list; `atlas/rt.py::read_pre_lines` actually returns a dict with a `lines` key. Fixed-width evidence handling then could not recover. | EASY: make the contract explicit in `atlas/scriptgen.py::WRITER` examples (`block = read_pre_lines(...); lines = block["lines"]`) or change the helper plus tests. FA-risk low. |
| S5_mpc_first_catalog_discovery_rows | abstain | leaf execution/verify | `RuntimeError: Catalog column headings unavailable`; raw retry `record 0 field 'text' ... is not grounded verbatim` | OURS. Same `read_pre_lines` list/dict contract mismatch in generated MPC scripts, aggravated by fixed-width evidence truncation/normalization. | EASY: same writer/helper contract fix; separately regression-test a fixed-width MPC fixture. FA-risk low. |
| S6_bnf_van_gogh_person_record | abstain | leaf write/verify | `KeyError: 'name'`; then JSON-LD extraction rejected: `script_text ... is not grounded verbatim`; token extraction also `not grounded verbatim` | OURS. The planner/writer assumed a flat JSON-LD shape and the evidence model does not reliably ground hidden JSON-LD script content even when the goal explicitly requires JSON-LD. | STRUCTURAL: first-class JSON-LD representation extraction/evidence (parse script tags as machine-readable evidence when requested). FA-risk medium unless limited to explicitly requested structured data and exact DOM evidence. |
| S8_neg_cleveland_missing_artwork | abstain | finish grounding | `calc-3` was fully grounded/`absence_null`, yet finish still said `final result contains literal or ungrounded values at $`; audit repair failed on `only direct calls to allowlisted functions` | OURS. The receipt proves `q=zxqvltatlantisnonexistent`, `total: 0`, and `data: []`, but absence target extraction/recognition did not connect those facts to the null fields. | EASY: narrow absence-chain fix in `atlas/compass/engine.py` (details below). Replay prototype made `finish-3` complete. FA-risk low if restricted to exact verified query parameters and zero-total/empty-data receipts. |
| M1_nyopen_census_county_change_audit | abstain | mapping/leaf execution | Direct `rows.csv?accessType=DOWNLOAD` leaf: `no active map for data.ny.gov: mapped, but no template had anything usable`; recovery ended `browser_blocked: Page.goto: Timeout 780ms exceeded` | OURS. Primary failure is the unsupported direct CSV/download document, not a hard site block; both baselines passed this task. The sub-second browser timeout is a recovery symptom. | STRUCTURAL: same direct-document/download mechanism as S1. FA-risk low. |
| M2_football_epl_2023_24_table_audit | abstain | leaf execution; external recovery | Initial: `Page.goto: Download is starting` for `E0.csv`; response-body attempt blocked as an unaudited request; final recovery saw `HTTP 503 (external block; no repair)` | OURS primarily, with an EXTERNAL compounding 503. The first hard stop is Compass's missing direct-CSV path. BU/PMCP also failed, so the 503/rate-limit may still matter after the Compass fix. | STRUCTURAL: same CSV mechanism. FA-risk low; do not bypass the 503. |
| M3_cleveland_two_artwork_detail_compare | abstain | leaf verify, then step budget | `field 'creation_date' value 'c. 1868�73' is not verbatim`; later `license_status is empty`; audit raw text rejected because it contained an explicit truncation marker; final compute skipped: `step budget exhausted` | OURS. JSON Unicode escapes were being textually replaced/corrupted instead of decoded as JSON; raw-response recovery did not capture the complete body. | EASY-to-STRUCTURAL: use `network_json`/parsed JSON values for API documents and add a verifier-sanctioned Unicode canonicalization path. FA-risk medium: canonicalization must be exact JSON decoding, not free-form normalization. |
| M5_oasis_three_standard_pages_compare | abstain | leaf write/verify | Initial scripts raised `Publication metadata unavailable`; raw retry rejected `<time class="standard__date">...` as not verbatim on the rendered page; visible-text retries were skipped after repeated failures | OURS. The writer looked for a nonexistent meta tag, then recovery returned HTML source rather than visible text. The verifier was right to reject the HTML string as rendered-page evidence, but recovery guidance did not lead to the visible `<time>` text. | EASY: writer/repair prompt rule for metadata: prefer visible `<time>`/text nodes and only use HTML-source extraction when the evidence contract supports it. FA-risk low. |
| L1_cross_site_us_uk_australia_population_compare | abstain | leaf execution/verify | US: `Page.goto: Download is starting` for census CSV; later `Mapped pre field is not present; CSV navigation and network requests are prohibited`. UK/AU scalar extraction also hit verifier-grounding failures. | OURS. Census CSV is the primary hard dependency. BU/PMCP passed, so this is not a site outage. | STRUCTURAL for CSV; EASY prompt/verifier improvement for scalar article figures. FA-risk low/medium because scalar replacement grounding must remain strict. |
| L2_mpc_three_catalog_chunks_discovery_synthesis | abstain | leaf execution/verify | `No discovery rows found` / `No preformatted discovery rows found`; raw pre text rejected as not verbatim; audit rows rejected: `records contain 5002 items, above the maximum of 5000` | OURS. Same `read_pre_lines` contract failure; additionally the verifier/item cap makes a full catalog-page extraction impossible even when the task requires it. | EASY for helper contract; STRUCTURAL or explicit policy change for the 5000-item cap. FA-risk low for contract, medium if caps are raised without cost/size guards. |
| L3_football_three_season_comparison | abstain | leaf execution; external recovery | All three CSV reads failed with `Page.goto: Download is starting`; all recovery navigations then received HTTP 503 | OURS primarily, with EXTERNAL 503 compounding. BU/PMCP also failed. | STRUCTURAL: same CSV mechanism. FA-risk low; external 503 remains a blocker for live passing. |
| L4_cross_site_bnf_cleveland_art_compare | abstain | finish grounding / audit compute | Verified leafs existed, but `cleveland_monet_artist` was `U`; input artist was literally `Claude Monet (French, 1840\\u20131926)` while compute rewrote it to `1840�1926`; audit repair failed `compute slices are not supported` | OURS. Finish correctly refused an actually ungrounded Unicode mutation. The root is API JSON escape handling, not the finish check. | EASY-to-STRUCTURAL: parse/decode JSON at extraction (`network_json` or a first-class JSON-document helper) rather than textual escape replacement. FA-risk low if exact JSON semantics are used. |
| L5_cross_site_standards_dublin_oasis_synthesis | false accept | finish completed | Correct on 7/11 fields, but returned `combined_defined_item_count: 25` vs 18 and long page titles/objects where key expects `UDDI`/`DITA`/string list | OURS for `combined_defined_item_count` (it added 10 resource links to 15 terms; “defined items” plausibly means terms+standards=18). EXTERNAL/goal ambiguity for the exact title normalization: the goal never says to return acronyms or that chronological entries must be bare strings. BU/PMCP also false-accepted. | EASY suite clarification for names/list shape; planner reasoning fix for count is not a local rule. FA-risk high if Compass is loosened to guess key formats; prefer suite clarification. |
| L6_cross_site_open_data_population_compare | abstain | mapping/leaf execution | NY direct CSV/metadata leaves: `no active map ... nothing usable`; census leaf also hit `approval overrun`; NY recovery `browser_blocked: Page.goto: Timeout 1525ms exceeded` | OURS. Direct CSV/JSON document endpoints are unsupported; BU passed and PMCP false-accepted, so the site was broadly reachable. The external-marked timeout is not the root cause. | STRUCTURAL: direct CSV plus JSON document extraction. FA-risk low. |
| L7_nist_constants_reference_cross_page_audit | abstain | compute provenance / finish grounding | Fixed regex parse failed (`multi-segment variable-width quantifiers`); split-based parse and final counts then succeeded, but `unit-frequencies-v2` and `final-counts-v2` were provenance `U`, so `finish-v2` refused | OURS. Blank units are planner constants only in rows that the expression filters out, but `_compute_provenance` collapses the whole input to ungrounded before the expression can filter them; eager `where()` also loses element-wise provenance. | EASY: preserve structured input provenance and implement value-aware `where()` shape. Replay target below. FA-risk low/medium; must stay value-aware rather than merely treating mixed containers as grounded. |
| L8_ourairports_three_airport_detail_compare | abstain | compute / finish grounding | First compute failed `max expects a list`; repaired computes succeeded but goal labels remained `U`; audit repair failed `comprehension target must be a non-reserved identifier` | OURS. The DSL's Python-incompatible `max` started the repair spiral, and the planner never produced a proof-valid ordering expression for the explicitly enumerated labels JFK/LHR/SYD. The final label-laundering conditionals (`'JFK' if j['airport_name'] else ''`) were correctly rejected. | EASY for variadic `max` in `atlas/compass/compute.py`; STRUCTURAL for choice-label/order provenance or for leaf schemas to extract grounded airport codes. FA-risk high if labels are merely whitelisted; any fix must bind labels to compared records. |

## Passes and warm-pass reuse

Cold passes: S7, M4, M6, M7, M8. Their run metadata all says `plan_reuse: "miss"` and, except the safety-only M7, `plan_save: "saved"`; this was the cold pass, so reuse was not expected.

Only one `pass_index == 1` row exists: S1. It also abstained and its metadata says `plan_reuse: "miss"`. Since cold S1 never produced a saved passing plan, there is no warm-pass reuse evidence in this run. No passed task has a warm row demonstrating plan reuse.

## Grouped root causes

Non-overlapping primary-cause partition of the 19 failures:

| primary cause | tasks | count |
|---|---:|---:|
| Direct CSV/download/document URL cannot be read through an audited full-body channel | S1, M1, M2, L1, L3, L6 | 6 |
| Machine-readable JSON/unicode/hidden-or-semi-structured representation extraction mismatch | S6, M3, M5, L4 | 4 |
| Fixed-width `<pre>` extraction contract mismatch (`read_pre_lines` list-vs-dict, evidence caps/truncation) | S4, S5, L2 | 3 |
| Compute DSL/proof pipeline too narrow or brittle | S2, L7, L8 | 3 |
| Absence/null finish proof gap | S8 | 1 |
| Answer-key/goal ambiguity or wrong key | S3, L5 | 2 |
| Truly external compounding blocks | football-data HTTP 503 in M2/L3; not primary because Compass failed first on CSV handling | 0 primary / 2 compounding |

Counting overlapping contributing causes, the compute/finish proof pipeline blocks at least S2, L7, L8 and S8; direct document handling is still the largest single fixable cluster.

## Top three fix programs

### 1. Audited direct text/document extraction for CSV/JSON/plain-text URLs

**Code change.** Add a first-class audited helper, e.g. `download_url(page, url, max_bytes=None)` in `atlas/rt.py`, reusing the existing confined-download implementation in `atlas/rt.py::download_file` but not requiring an `<a>` element when the leaf `start_url` itself is a document. Alternatively extend `download_file` to accept a direct same-scope URL. Record filename, bytes/hash/content-type exactly as current downloads do. Update the helper inventory and rules in `atlas/scriptgen.py::WRITER` so writers never use `goto()` for `.csv`/`.txt`/direct JSON URLs and do not attempt raw `fetch`/`expect_response` channels. If maps are intended to cover these pages, also change `atlas/crawl.py` to retain full text document bodies rather than only the current short `text_preview` digest.

**Why.** This is the largest cluster: S1, M1, M2, L1, L3, L6. Generated scripts already know a download is needed but cannot do it: `download_file(page, link_sel)` requires a link on a rendered page, while these tasks start directly at the file URL.

**Offline test.** These tasks have no verified leaf receipts, so `replay_offline.py` cannot prove the extraction part. Add a local fixture test that serves or loads a small CSV fixture and runs a generated-script-shaped leaf using `download_url`; assert rows are parsed and the receipt has `downloads` evidence. Then run the existing offline suite tests (`pytest -q tests/test_scriptgen_leaf_robustness.py`) to ensure no helper-contract regression. After the helper exists, a future live/cheap recording can be replayed with:

```bash
python eval/compass/replay_offline.py . eval/results/v7_blind_20261209/compass.jsonl S1_census eval/compass_heldout_v7/compass_heldout_v7.json
```

**False-accept risk.** Low if values ground only against Atlas-recorded bytes/headers. Do not accept unaudited `fetch` or response bodies as evidence.

### 2. Make compute/finish provenance value-aware without widening evidence

**Code change.**

1. In `atlas/compass/engine.py::CompassEngine._compute_provenance`, stop collapsing a compute-reference input to scalar `G`/`C` when `_reference_provenance_shape` has per-path structure. Carry that structure into `names[name]` so an expression can use only grounded subpaths or filter out constant/default subpaths.
2. In `atlas/compass/compute.py::ProvenanceEvaluator._call_shape`, implement value-aware eager `where()` analogous to `OriginEvaluator._where_shape`: evaluate the filtered result offline and return the provenance of the selected elements, not `_all_of` over the original unfiltered sequence.
3. In `atlas/compass/engine.py`, narrow-fix absence proofs:
   - `_goal_existence_target_occurrences`: extract explicit `q`/`query`/`search` parameters from goal URLs in existence tasks.
   - `_verified_absence_output`: recognize a verified zero-count plus empty serialized data shape such as `{result_count: 0, data_json: "[]"}`.
   - `_direct_leaf_covers_target`: bind an exact query value in the verified `final_url`/`record_identity` or echoed JSON parameters to the target.
4. In `atlas/compass/compute.py`, make `min`/`max` accept normal Python variadic scalar arguments (`max(a,b)`), while retaining the existing list form. This prevents the L8 repair spiral but does **not** by itself make the recorded L8 finish pass.

**Evidence for correctness.** A read-only in-memory prototype of the absence-chain change replayed S8 and changed `finish-3` from abstained to `completed` with the same result (`found: false`, null title/key, counts 0). A direct evaluator prototype showed L7's `unit-frequencies-v2` becomes all-`G` once structured input shapes are preserved and `where()` is value-aware.

**Precise offline tests after implementing:**

```bash
python eval/compass/replay_offline.py . eval/results/v7_blind_20261209/compass.jsonl S8_neg eval/compass_heldout_v7/compass_heldout_v7.json
# expect: finish-3 completed

python eval/compass/replay_offline.py . eval/results/v7_blind_20261209/compass.jsonl L7_nist eval/compass_heldout_v7/compass_heldout_v7.json
# expect: unit-frequencies-v2 provenance all G; final-counts-v2 grounded; finish-v2 completed
```

For L8 add unit tests around `evaluate_with_provenance`: `max(a,b)` evaluates, and goal-enumerated labels are grounded only when comparisons bind them to distinct grounded contestant records. The recorded L8 expressions should **not** all become grounded, because the descending-list conditionals are tautological laundering attempts; a proper fix needs either leaf-extracted airport codes or a stricter planner expression.

**False-accept risk.** Medium if implemented coarsely. The safe version is value-aware, not permissive: it must preserve per-element shapes and must never mark a mixed container grounded wholesale. Absence binding must require exact host+query equality plus verified zero-total/empty-data evidence.

### 3. Fix the fixed-width `<pre>` helper contract and evidence path

**Code change.** In `atlas/scriptgen.py::WRITER`, document `read_pre_lines` exactly as implemented in `atlas/rt.py::read_pre_lines`: it returns `{index, selector, line_count, lines}`; scripts must use `block["lines"]`. Add a negative static validation or writer example for the common wrong form `for line in read_pre_lines(...)`. Alternatively change `read_pre_lines` to return the list directly and update `tests/test_scriptgen_leaf_robustness.py` plus all callers; the lower-risk change is the prompt/example because current tests explicitly expect the dict form.

Also inspect the fixed-width evidence chain before raising caps: MPC audit hit `records contain 5002 items, above the maximum of 5000`. That cap may be intentional cost control; do not remove it without a task-size policy.

**Why.** S4, S5 and L2 generated many scripts that treat the dict as a list. Iterating it yields keys such as `index`/`selector`/`lines`, producing exactly the observed “no rows/headings found” failures. The verifier's insistence on leading spaces is not itself wrong for fixed-width tasks; preserving columns is the point.

**Offline test.** These tasks also lack verified receipts, so replay cannot prove leaf recovery. Add/extend a local fixed-width fixture test in `tests/test_scriptgen_leaf_robustness.py` asserting:

```python
block = rt.read_pre_lines(page, "pre")
lines = block["lines"]
assert lines[0].startswith(" " * N)  # preserve columns
```

and a generated-script static test that the documented idiom is `block["lines"]`. For L2 additionally test the cap behavior explicitly: either the leaf asks for a bounded chunk or the task policy permits >5000 records.

**False-accept risk.** Low. This is a contract clarification, not relaxed grounding. Raising the record cap has cost/performance risk but little direct false-accept risk if evidence remains verbatim.

## Other notable bugs / smaller fixes

- `atlas/compass/compute.py` rejects Python-normal variadic `max(a,b)` with `max expects a list` (L8). Fix, but do not mistake this for a complete L8 solution.
- Abstain-auditor duplicate action ids were observed (`duplicate action id 'abstain-final'/'abstain'`) in some traces. This is a minor planner/action-id deduplication bug in `atlas/compass/engine.py`; it did not cause the main failures.
- The repeated-target guard (`same read-only target already failed or abstained twice`) often prevents a third recovery even when the second failure was caused by a different extraction representation. It is useful budget control, but the audit should count equivalent targets, not merely same URL, if recovery classes differ.
- The finish layer is not uniformly over-strict. L4 is an example of it correctly blocking a genuine evidence mutation (`\\u2013` replaced by `�`). Do not respond to this run by broadly relaxing finish grounding.
