# Compass product gate

Base: #288, `1bd251fe`. Work stays in stacked drafts. No production rollout.

1. Rendered proof: local candidate `98516b8f` requires Chromium text, geometry
   and accessibility agreement. Static structure can veto, never authorize.
   120 replay and evidence tests and 229 related tests passed. Adversarial
   fixtures and independent review pending. No accuracy claim.
2. v12: blind author, adversarial fixture author and metrics implementation isolated.
   Do not show tasks or keys to implementers. Freeze inputs and a reviewed engine
   separately before any evaluation. v8-v11 are development only; heldout4 stays sealed.
3. Default: **off**. No paired v12 result. A 3x second-visit win is the floor,
   5x the target, never at the expense of accuracy. Include all fallback time.
4. MCP: the opt-in endpoint replaces generic page-text matches with live proof.
   Candidates `3da41440` and `c74f32ea` add private receipts and per-token tools.
   The loopback client passed cold, save, exact, reworded and sibling visits
   with changing prices using real HTTP and Chromium but a layout test double.
   LayoutStore, hosted integration, review and a capped model mode are pending.
   The current endpoint uses no model. No public deployment.
5. Shadow: pending. No paired observations yet; disagreement count unknown.
6. Packaging: `719bf016` contains a proposed Fly recipe and Grok Bot instructions.
   28 connector and trace tests passed including config validation. The entrypoint
   depends on LayoutStore. Docker, Inspector, Fly and Grok Bot are not verified.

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
