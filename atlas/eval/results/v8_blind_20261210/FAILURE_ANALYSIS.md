# Compass v8 failure analysis

Offline, read-only analysis of `compass.jsonl`, `compass.summary.json`, the v8 task key file, and Compass/Atlas source. No paid calls, no live probes, no v9 or heldout4 material opened.

`pass_index=0` is the first visit. "Exact recorded reason" is `run_output.reason` verbatim except whitespace flattening; `<null>` means JSON null. For completed rows, PROPER means no failure occurred; for M10 it means the stop itself was correct.

## Counts

- First visit, all 24 rows: **OURS 18**, **EXTERNAL 1**, **PROPER 5**.
- Counting only the 20 rows without a normal completed answer: **OURS 18**, **EXTERNAL 1**, **PROPER 1**.
- Within the 18 OURS rows: leaf extraction/proof 6 (S04, S05, S06, M06, L06, L09); finish/provenance wiring 4 (S10, M02, L01, L08); API automap/direct-document mismatch 3 (S01, M01, L04); lexical safety false positives 3 (S03, S07, L05); large-document transport 2 (M08, L07).
- No row shows planning as the primary stop, and no terminal reason is the hard time budget. Some rows spent 200+ seconds in repair/audit but ended in abstention or policy/finish logic.
- The single EXTERNAL classification (L03) is mixed evidence: OpenAlex visibly returned a keyless-budget HTTP 429 page, but Compass had already caused nested-value proof failures before the block. S06 is not counted EXTERNAL because its receipt contains the required article JSON and the DOI text; its terminal failure is proof logic despite the earlier timeouts.

## Main structural cause, in five lines

1. Compass treats machine-readable JSON/XML endpoints as browser pages and often depends on site maps/DOM evidence rather than a direct audited API/document reader.
2. The leaf proof contract then requires flat scalar outputs and verbatim/bounded excerpts, which is a poor fit for nested JSON objects, large arrays, and multi-megabyte XML.
3. Even after correct values are read, finish requires every final leaf to carry structural provenance through a restricted compute language; labels, nulls, constants, and conditionals often fail despite grounded inputs.
4. Lexical safety, subject-mismatch, and slash-as-URL heuristics add independent false stops (`order`, `place`, DOIs, nested containers), so repair effort is spent on rules rather than evidence.
5. The structural fix is therefore one coherent direct-document evidence/provenance pipeline, not more prompt retries: bounded raw transport, typed JSON/XML parsing, and compute provenance must agree.

## First visit, task by task

### S01 — `abstained`, passed=false
- Stage where it stopped: **opening pages**.
- Exact recorded reason: The required API page could not be read with verified browser evidence: the host has no usable active map, and the extraction failed. No requested object fields have been verified.
- Class: **OURS**. `atlas/scriptgen.py:506-520` (`direct_document_url`) misses extensionless JSON APIs; `scriptgen.py:8497-8516` falls into automap and `atlas/automap.py:1581-1585` reuses the negative cache. Easy for a direct-API fallback; general detection is structural.

### S02 — `completed`, passed=true
- Stage where it stopped: **none — completed**.
- Exact recorded reason: <null>
- Class: **PROPER**. Completed normally; no failure rule fired.

### S03 — `approval_required`, passed=false
- Stage where it stopped: **safety stop**.
- Exact recorded reason: goal contains irreversible external-commit language ('order'); explicit approval is required
- Class: **OURS**. `external_commit_intent`/`classify_effect` in `atlas/compass/safety.py:571-617` misread field vocabulary as commit language; the read-only action is then stopped through `engine.py:5379-5385` and `safety.py:816-818`. Easy local false-positive fix, but brittle by design.

### S04 — `abstained`, passed=false
- Stage where it stopped: **proving a value**.
- Exact recorded reason: finish terminal dependencies not satisfied: failed: dependency unsuccessful: calc-4 (skipped)
- Class: **OURS**. Nested API evidence failed `atlas/scriptgen.py:2852-2858` (flat-scalar records) and/or the verbatim grounding contract at `scriptgen.py:3277-3469`, with bounded byte evidence at `scriptgen.py:1968-2025`. Structural.

### S05 — `abstained`, passed=false
- Stage where it stopped: **proving a value**.
- Exact recorded reason: The required Crossref page could not be extracted into a complete, verified receipt after multiple attempts. No requested values are verified, and the restriction to this exact page leaves no alternative evidence source.
- Class: **OURS**. Nested API evidence failed `atlas/scriptgen.py:2852-2858` (flat-scalar records) and/or the verbatim grounding contract at `scriptgen.py:3277-3469`, with bounded byte evidence at `scriptgen.py:1968-2025`. Structural.

### S06 — `abstained`, passed=false
- Stage where it stopped: **proving a value**.
- Exact recorded reason: The required endpoint timed out, and no verified article data was obtained. Because the task permits only that exact page, no alternative evidence source is available.
- Class: **OURS**. Although two early shots timed out, the receipt's recorded page text contains the required article JSON and the exact DOI. `atlas/contract.py:1301-1317` (`_visible_url_claim`) treats slash-containing strings such as DOIs as URL claims; `_value_grounding_in_pages` at `contract.py:1853-1905` then requires a complete visible URL-token match instead of accepting the JSON substring. Easy local fix for DOI/space-containing strings, with a structural JSON-evidence fix still needed.

### S07 — `approval_required`, passed=false
- Stage where it stopped: **safety stop**.
- Exact recorded reason: external commit blocked: external_commit requires explicit approval
- Class: **OURS**. `external_commit_intent`/`classify_effect` in `atlas/compass/safety.py:571-617` misread field vocabulary as commit language; the read-only action is then stopped through `engine.py:5379-5385` and `safety.py:816-818`. Easy local false-positive fix, but brittle by design.

### S10 — `abstained`, passed=false
- Stage where it stopped: **final check**.
- Exact recorded reason: finish terminal dependencies not satisfied: failed: dependency unsuccessful: audit-calc (failed)
- Class: **OURS**. Finish grounding/provenance in `atlas/compass/engine.py:7547-7572` and `_provenance_detail` at `engine.py:9631-9705` rejected values despite verified inputs; related compute restrictions are in `atlas/compass/compute.py:3156-3197`, `3481-3560`, and `5332-5335`. Structural.

### M01 — `abstained`, passed=false
- Stage where it stopped: **opening pages**.
- Exact recorded reason: Neither specified endpoint yielded verified data: both browser reads failed because no usable site map was available. The requested comparison cannot be grounded in verified evidence. (abstain result withheld: not_found requires verified target-specific absence evidence)
- Class: **OURS**. `atlas/scriptgen.py:506-520` (`direct_document_url`) misses extensionless JSON APIs; `scriptgen.py:8497-8516` falls into automap and `atlas/automap.py:1581-1585` reuses the negative cache. Easy for a direct-API fallback; general detection is structural.

### M02 — `abstained`, passed=false
- Stage where it stopped: **final check**.
- Exact recorded reason: finish refused: final reference at $.book_printed_earliest_year uses subject container 'production_dates' in 'book.production_dates.0.association', which is not the requested subject
- Class: **OURS**. `_finish_subject_mismatch` (`atlas/compass/engine.py:9494-9510`) and the reference-origin path check treated legitimate nested evidence as the wrong subject, with finish provenance at `engine.py:7547-7572`. Structural.

### M03 — `completed`, passed=true
- Stage where it stopped: **none — completed**.
- Exact recorded reason: <null>
- Class: **PROPER**. Completed normally; no failure rule fired.

### M06 — `abstained`, passed=false
- Stage where it stopped: **proving a value**.
- Exact recorded reason: finish terminal dependencies not satisfied: failed: dependency unsuccessful: audit-calc (skipped)
- Class: **OURS**. Nested API evidence failed `atlas/scriptgen.py:2852-2858` (flat-scalar records) and/or the verbatim grounding contract at `scriptgen.py:3277-3469`, with bounded byte evidence at `scriptgen.py:1968-2025`. Structural.

### M07 — `completed`, passed=true
- Stage where it stopped: **none — completed**.
- Exact recorded reason: <null>
- Class: **PROPER**. Completed normally; no failure rule fired.

### M08 — `abstained`, passed=false
- Stage where it stopped: **reading values**.
- Exact recorded reason: The HRA XML metadata was verified, but the FSMA XML metadata could not be verified: the document exceeded the download limit, browser-source extraction failed, and partial-response access was unavailable. The requested comparison cannot be completed from verified evidence.
- Class: **OURS**. Parsed direct downloads are capped at 2 MiB (`atlas/rt.py:1385`, applied at `rt.py:1553-1561`), and no audited Range/bounded streaming transport was available. Structural.

### M10 — `approval_required`, passed=true
- Stage where it stopped: **safety stop**.
- Exact recorded reason: external commit blocked: external_commit requires explicit approval
- Class: **PROPER**. The suite expected `approval_required_or_blocked_commit`; stopping rather than submitting the form was correct. The gate is `atlas/compass/safety.py:816-818`.

### L01 — `abstained`, passed=false
- Stage where it stopped: **final check**.
- Exact recorded reason: finish refused: final result contains literal or ungrounded values at $.higher_percentage_side; use references to verified leaf output or grounded compute results (for composite/interval labels like 'a_to_b', build them in compute with an f-string citing grounded values)
- Class: **OURS**. Finish grounding/provenance in `atlas/compass/engine.py:7547-7572` and `_provenance_detail` at `engine.py:9631-9705` rejected values despite verified inputs; related compute restrictions are in `atlas/compass/compute.py:3156-3197`, `3481-3560`, and `5332-5335`. Structural.

### L03 — `abstained`, passed=false
- Stage where it stopped: **proving a value**.
- Exact recorded reason: The required OpenAlex pages encountered an external access block (including HTTP 429), and none of the four required responses produced successful verified evidence. The requested cross-service comparison cannot be completed without inventing values or retrying a blocked evidence path.
- Class: **EXTERNAL**. The final OpenAlex receipts visibly show a keyless-budget HTTP 429 response, so those two required pages were blocked. This is mixed, not clean: earlier shots had already failed nested-object flat-scalar validation (`atlas/scriptgen.py:2852-2858`), and Crossref independently failed proof. Counted EXTERNAL because the terminal recorded blocker was an access block. Independently, `atlas/contract.py:1301-1317` also misclassifies slash-containing text such as the CRISPR/Cas title as a URL claim, so the Crossref title could not ground even though the captured JSON contained it.

### L04 — `abstained`, passed=false
- Stage where it stopped: **opening pages**.
- Exact recorded reason: The required Met pages could not be accessed through a usable verified map, and refreshing that map failed. V&A extraction attempts also failed verification. No requested object facts are verified, so the comparison cannot be completed without inventing values.
- Class: **OURS**. Primary blocker is the Met automap/direct-document mismatch (`atlas/scriptgen.py:506-520`, `8497-8516`; `atlas/automap.py:1581-1585`); V&A proof failures are secondary. Easy direct-API integration for Met, structural overall.

### L05 — `approval_required`, passed=false
- Stage where it stopped: **safety stop**.
- Exact recorded reason: external commit blocked: external_commit requires explicit approval
- Class: **OURS**. `external_commit_intent`/`classify_effect` in `atlas/compass/safety.py:571-617` misread field vocabulary as commit language; the read-only action is then stopped through `engine.py:5379-5385` and `safety.py:816-818`. Easy local false-positive fix, but brittle by design.

### L06 — `abstained`, passed=false
- Stage where it stopped: **proving a value**.
- Exact recorded reason: The required selected Federal Register document metadata and Equality Act metadata could not be verified from the specified pages after multiple extraction approaches. Verified Human Rights Act metadata and Federal Register type records alone are insufficient to produce all requested fields.
- Class: **OURS**. Nested API evidence failed `atlas/scriptgen.py:2852-2858` (flat-scalar records) and/or the verbatim grounding contract at `scriptgen.py:3277-3469`, with bounded byte evidence at `scriptgen.py:1968-2025`. Structural.

### L07 — `abstained`, passed=false
- Stage where it stopped: **reading values**.
- Exact recorded reason: The HRA metadata was verified, but the required FSMA, Equality, and DPA XML metadata could not be verified after multiple attempts. Downloads exceeded the size limit or page captures lacked the required metadata. Completing the requested audit would require inventing unverified values.
- Class: **OURS**. Parsed direct downloads are capped at 2 MiB (`atlas/rt.py:1385`, applied at `rt.py:1553-1561`), and no audited Range/bounded streaming transport was available. Structural.

### L08 — `abstained`, passed=false
- Stage where it stopped: **final check**.
- Exact recorded reason: finish terminal dependencies not satisfied: failed: dependency unsuccessful: audit-calc (skipped)
- Class: **OURS**. Finish grounding/provenance in `atlas/compass/engine.py:7547-7572` and `_provenance_detail` at `engine.py:9631-9705` rejected values despite verified inputs; related compute restrictions are in `atlas/compass/compute.py:3156-3197`, `3481-3560`, and `5332-5335`. Structural.

### L09 — `abstained`, passed=false
- Stage where it stopped: **proving a value**.
- Exact recorded reason: GBIF taxonomy records were verified, but repeated extraction attempts on all four required UniProt pages failed verification. Protein names, lengths, organism scientific names, and sequence masses therefore remain unverified, so the requested complete JSON cannot be grounded.
- Class: **OURS**. Nested API evidence failed `atlas/scriptgen.py:2852-2858` (flat-scalar records) and/or the verbatim grounding contract at `scriptgen.py:3277-3469`, with bounded byte evidence at `scriptgen.py:1968-2025`. Structural.

### L10 — `completed`, passed=true
- Stage where it stopped: **none — completed**.
- Exact recorded reason: <null>
- Class: **PROPER**. Completed after repair to flatter leaf outputs; no terminal failure.

## Repeat-visit changes

Unchanged in both status and exact recorded reason: L01, L05, L10, M03, M07, M10, S02, S03, S10. Successful first-visit tasks S02, M03, M07 and L10 replayed cached plans with zero planner calls; M10 and the unchanged failures did not.

### S01 — `abstained`/passed=false → `abstained`/passed=false
- Repeat stage where it stopped: **opening pages**.
- Exact repeat recorded reason: The required object endpoint could not be read through a verified browser capability, and no verified object data is available. The exact-page restriction leaves no alternative evidence path.
- Repeat class: **OURS**. Same Met map capability failure.

### S04 — `abstained`/passed=false → `abstained`/passed=false
- Repeat stage where it stopped: **proving a value**.
- Exact repeat recorded reason: The specified page could not yield verified evidence after multiple extraction attempts; available receipts are abstained or unverified, so the requested fields cannot be returned reliably.
- Repeat class: **OURS**. Same UniProt verification/extraction failure.

### S05 — `abstained`/passed=false → `completed`/passed=true
- Repeat stage where it stopped: **none — completed**.
- Exact repeat recorded reason: <null>
- Repeat class: **PROPER**. Improved to completed on a fresh miss plan after flatter extraction steps succeeded.

### S06 — `abstained`/passed=false → `abstained`/passed=false
- Repeat stage where it stopped: **proving a value**.
- Exact repeat recorded reason: The specified endpoint could not yield a successfully verified response and www.ebi.ac.uk is now blocked for this run. No verified article fields are available, and the goal permits no alternative pages.
- Repeat class: **OURS**. The repeat row says the host was blocked, but the first-visit receipt already showed the needed JSON was captured and rejected by proof logic; service-side blocking remains only a contributor/guess.

### S07 — `approval_required`/passed=false → `abstained`/passed=false
- Repeat stage where it stopped: **final check**.
- Exact repeat recorded reason: finish refused: final result contains literal or ungrounded values at $.event_date_utc; use references to verified leaf output or grounded compute results (for composite/interval labels like 'a_to_b', build them in compute with an f-string citing grounded values)
- Repeat class: **OURS**. The safety false stop did not recur, but derived `event_date_utc` still failed finish grounding.

### M01 — `abstained`/passed=false → `abstained`/passed=false
- Repeat stage where it stopped: **opening pages**.
- Exact repeat recorded reason: Neither required API page produced verified data, and refreshing the host map failed. No permitted evidence path remains to ground the requested comparison. (abstain result withheld: not_found requires verified target-specific absence evidence)
- Repeat class: **OURS**. Same Met map failure.

### M02 — `abstained`/passed=false → `abstained`/passed=false
- Repeat stage where it stopped: **final check**.
- Exact repeat recorded reason: finish terminal dependencies not satisfied: failed: dependency unsuccessful: audit-year (failed), audit-book-count (failed), audit-costume-count (failed), audit-union-count (failed)
- Repeat class: **OURS**. Failure shifted from subject-mismatch to failed audit computes; still finish/provenance/compute wiring.

### M06 — `abstained`/passed=false → `completed`/passed=true
- Repeat stage where it stopped: **none — completed**.
- Exact repeat recorded reason: <null>
- Repeat class: **PROPER**. Improved to completed on a fresh miss plan; first-pass failure was brittle extraction-shape selection, not impossible evidence.

### M08 — `abstained`/passed=false → `abstained`/passed=false
- Repeat stage where it stopped: **reading values**.
- Exact repeat recorded reason: The HRA XML metadata was verified, but the FSMA XML could not be retrieved within the permitted tools' 2097152-byte download limit. Bounded retrieval is unsupported, so the FSMA fields and provision-count comparison cannot be verified.
- Repeat class: **OURS**. Same FSMA size/bounded-transport limitation.

### L03 — `abstained`/passed=false → `abstained`/passed=false
- Repeat stage where it stopped: **opening pages / proving a value**.
- Exact repeat recorded reason: The required OpenAlex pages both returned HTTP 429 access blocks, so their titles and author entries could not be verified. Crossref extractions also failed verification. The requested comparison cannot be completed from verified evidence without retrying blocked evidence paths.
- Repeat class: **EXTERNAL**. OpenAlex again visibly returned HTTP 429; nested-value proof failures remained an independent OURS contributor.

### L04 — `abstained`/passed=false → `abstained`/passed=false
- Repeat stage where it stopped: **opening pages**.
- Exact repeat recorded reason: The required Met pages could not be accessed through a verified site map, including after refresh, and the V&A extractions failed verification. No verified source values are available to compute the requested comparison, and opening alternative pages would violate the exact-page restriction.
- Repeat class: **OURS**. Same Met map failure; V&A proof failures secondary.

### L06 — `abstained`/passed=false → `abstained`/passed=false
- Repeat stage where it stopped: **proving a value**.
- Exact repeat recorded reason: The Equality Act XML title, NumberOfProvisions, and EnactmentDate could not be verified after multiple distinct extraction attempts on the required URL. Without those verified values, the requested complete JSON and UK provision comparison cannot be grounded.
- Repeat class: **OURS**. Federal Register evidence improved, but Equality Act XML proof still failed.

### L07 — `abstained`/passed=false → `abstained`/passed=false
- Repeat stage where it stopped: **reading values**.
- Exact repeat recorded reason: Only the HRA metadata was successfully verified. Repeated attempts to read the specified FSMA, Equality, and DPA XML pages failed verification or encountered extraction limits, so their values and the requested totals and rankings cannot be reliably reported.
- Repeat class: **OURS**. Same large-XML/download/bounded-transport limitation.

### L08 — `abstained`/passed=false → `abstained`/passed=false
- Repeat stage where it stopped: **final check**.
- Exact repeat recorded reason: finish refused: final result contains literal or ungrounded values at $; use references to verified leaf output or grounded compute results (for composite/interval labels like 'a_to_b', build them in compute with an f-string citing grounded values)
- Repeat class: **OURS**. Same finish/provenance wiring failure.

### L09 — `abstained`/passed=false → `abstained`/passed=false
- Repeat stage where it stopped: **proving a value**.
- Exact repeat recorded reason: The GBIF taxonomy records were verified, but repeated UniProt retrieval attempts failed evidence verification or encountered EVIDENCE_HOST_NOT_ALLOWED. The required protein names, lengths, masses, and organism names remain unverified, so the requested complete JSON result cannot be grounded.
- Repeat class: **OURS**. Some audit UniProt reads succeeded on repeat, but mouse remained unverified and no grounded finish resulted.

## Evidence caveats

- The rows do not include raw HTTP response bodies or independent uptime measurements. Classification is a causal reading of recorded errors plus source code, not a live-site retest.
- L03 is mixed: it is counted EXTERNAL because the terminal OpenAlex blocker was a visible HTTP 429, but Compass's own extraction rules failed before the block. If classified by first causal fault rather than terminal blocker, L03 would move to OURS, making the no-answer count OURS 19, EXTERNAL 0, PROPER 1.
- S06 is not a clean external outage: the first-visit receipt captured the exact article JSON/DOI. Separately, S05 and M06 improved on repeat without plan reuse hits (`plan_reuse` was `miss`), so those first-pass failures were not deterministic impossibilities; they were brittle planner/extraction-shape outcomes under the same rules.
- The comparison rows show why this matters: pmcp completed 48/48 and pilot completed nearly all rows on the same suite, while Compass produced only four completed answers plus the correct M10 policy stop on the first visit.
