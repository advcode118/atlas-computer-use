# Compass product gate

Base: #288, `1bd251fe`. Work stays in stacked drafts. No production rollout.

1. Rendered proof: **blocked after three reviews**. Candidate `a19d5fc3` passed
   139 targeted tests but still produced two false answers. Keep it local.
   Neither direct lookup nor replay is approved. See the failure log below.
2. v12: blind author, adversarial fixture author and metrics implementation isolated.
   Do not show tasks or keys to implementers. Freeze inputs and a reviewed engine
   separately before any evaluation. v8-v11 are development only; heldout4 stays sealed.
3. Default: **off**. No paired v12 result. A 3x second-visit win is the floor,
   5x the target, never at the expense of accuracy. Include all fallback time.
4. MCP: **blocked by the proof dependency**. The proposed endpoint attempts to
   replace generic page-text matches with rendered checks.
   Candidates `3da41440` and `c74f32ea` add private receipts and per-token tools.
   The loopback client passed cold, save, exact, reworded and sibling visits
   with changing prices using real HTTP and Chromium but a layout test double.
   LayoutStore, hosted integration, review and a capped model mode are pending.
   The current endpoint uses no model. No public deployment.
5. Shadow: pending. No paired observations yet; disagreement count unknown.
6. Packaging: hold the proposed Fly recipe and Grok Bot instructions with the
   service. Docker, Inspector, Fly and Grok Bot are not verified.

## Unresolved rendered evidence failures

Round 3 reproduced both cases in real Chromium through `read_table` and Pilot
direct and warm paths. Each should be `unsure`, never a verified receipt:

- `$1<span role="deletion">2</span><span role="insertion">9</span>` was
  concatenated into `$129`. The accessibility tree identifies a correction,
  not a single price. Do not infer a corrected value from this markup.
- `<td aria-roledescription="Obsolete price, now $99">$12</td>` returned
  `$12`. The contradiction is in AX role properties, not the node description.

The review budget is exhausted. No fourth round, engine tag, deployment, or
promotion. Keep the verifier and dependent service out of the published stack.
For future design work, require positive evidence of one unambiguous value,
not just equal flattened strings or an expanding list of forbidden markup.
The deadline guard rejects late answers but does not interrupt validation.

Local test-only commit `6642b287` ran against unchanged `a19d5fc3` with Chromium
and loopback HTTP: **39 passed, 5 failed**. The two false accepts above failed
both without a layout and with a previously observed schema (four failures).
The fifth was a safe abstention on a synchronously script-built table. Fixtures
use exact displayed header case to exercise the intended validation, plus two
separate label mismatch controls. These are development checks, not v12 tasks.
All five failures remain ordinary assertions, not skips or expected failures.

## Decision log

- Check weekly usage before Devin delegations; stop at 20% remaining or unknown.
- No paid run: this checkout lacks the designated spend ledger and the outstanding
  project reservation has not been reconciled. See SPEND.md.
- Every candidate diff needs independent review before publication. Record any
  unresolved findings here and keep affected changes out of the release.
- Global backend target: local SQLite or hosted Postgres plus private object
  storage. Allow sharing only approved anonymous URL + header layouts, never
  page contents, session state, answers, input values or traces. Reject logged-in
  browsing in this pilot. Rate limits and session handles are process-local;
  multi-region hosting needs a shared coordinator before enabling replicas.
- Independent protocol review found an ordering violation. Authoring started
  before the reviewed engine and protocol hash were published. Isolation does
  not cure it. First collection is rehearsal only and excluded from qualification.
  A new independent collection is required after publication. No eligible result
  or engine freeze tag exists. Require per-task retention against every comparator.
- Rendered review blocked `98516b8f` on overlays, HTTP Refresh and contradictory
  accessibility descriptions. MCP review blocked `c74f32ea` on unit case, row
  verification, drift accounting, inaccurate save receipts and shutdown cleanup.
  No candidate is approved for deployment.
- Review fixes: `c8cd396a` checks overlays, refresh and AX conflicts and uses
  exact labels for public reads (130 tests passed). `40ee7c94` enforces exact
  units, requires evidence of the requested row in the client, separates save
  from answer receipts, closes both stores and counts only confirmed drift as
  a layout failure (31 tests passed). These checks do not replace a hosted test.
  `14fa7127` clarified the baseline and chronology. Re-review required.
- Independent review approved the protocol only at `65c86831`, SHA-256
  `0c138cb0d9e2ec123c82c48e3431fa8dcf9e5366ad449365119512db05494d3f`.
  The protocol branch was pushed; T3 selected Cursor Origin and did not open
  the GitHub draft. No qualifying run is authorized.
- Rendered review 2 found conflicting row and descendant accessibility metadata
  and late validation. Round 3 confirmed those fixes but blocked the candidate
  on the separate failures above.
- Service review 2: `0260258c` rejects conflicting token settings, binds the
  client to the expected row indices and rejects non-array price configuration.
  37 connector tests passed; this does not clear the rendered-proof dependency.

## Excluded rehearsal

Keep `7a5fed0951249bd4c2d6d7e25f587c200d976e37` isolated. Never use these
families for promotion, tuning or a speed claim. An independent curator must
exclude them from the post-freeze collection without disclosing their contents
to implementers. No evaluation was run. Aggregate validation found 30 distinct
aligned IDs, 10 per stratum, 20 keyed pairs with different sibling answers
and 10 null pairs. All 30 are marked verified by the author; the audit did not
re-check factual correctness.

The manifest hashes the author's CRLF files. Git stored LF blobs. Reconstructing
CRLF from the committed bytes reproduces both manifest hashes exactly. Do not
rewrite the commit or accept normalized hashes in a qualifying run. Future inputs
must match the manifest byte-for-byte in Git and after checkout.

| Artifact | SHA-256 (Git LF blob) | SHA-256 (author CRLF) |
| --- | --- | --- |
| Tasks | `1ec8270df9086fa63d29f2ae764f01d92db028ada4837758249920e03bb42a24` | `83423e5070df75c4efe9d158efbf6f8f1250b5a92826311fba8cce245da6e20d` |
| Keys | `8e822b5055c1ac132787137af32a9e0c549db7cfe99be9f197243daf7008c5ae` | `066a723f1f1d3d7a4124b9d39161fbc772f8e85999927847f0a8eecc0b575a41` |
