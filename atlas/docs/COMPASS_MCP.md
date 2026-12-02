# Compass MCP

Compass MCP exposes Atlas Compass as a local **stdio MCP server** for unmodified host agents. Claude Code,
Antigravity, or Cursor remains the user-facing planning agent; Compass supplies verified browser evidence, reusable
site actions, deterministic computation, typed failure diagnostics, and hard safety gates.

The host agent chooses tools and composes the answer. The Compass process owns enforcement: host/auth scope,
first-contact mapping, leaf execution, raw network/effect audits, finish verification, plan reuse, budgets, secret
redaction, and cleanup. `$0` below means **zero Compass/Atlas LLM calls**; it does not mean zero network use or zero
wall time.

## 1-minute setup

Requires Python 3.11+.

```bash
pip install -e '.[mcp]' && playwright install chromium
```

Verify the installed entrypoint:

```bash
atlas-mcp --help
```

### Claude Code

```bash
claude mcp add --transport stdio compass-mcp -- atlas-mcp --allow-host example.com
```

### Cursor

Create or edit `.cursor/mcp.json` in the workspace (or `~/.cursor/mcp.json` globally):

```json
{
  "mcpServers": {
    "compass-mcp": {
      "command": "atlas-mcp",
      "args": ["--allow-host", "example.com"]
    }
  }
}
```

### Antigravity

Create or edit `mcp_config.json` in the workspace at `.agents/mcp_config.json` (or globally at
`~/.gemini/config/mcp_config.json`):

```json
{
  "mcpServers": {
    "compass-mcp": {
      "command": "atlas-mcp",
      "args": ["--allow-host", "example.com"]
    }
  }
}
```

Replace `example.com` with the host or hosts you intend to use. Repeat the argument as two entries for each host,
for example `"--allow-host", "example.com", "--allow-host", "docs.example.org"`. Host matching is exact after
canonicalization; use `--allow-host '*.example.com'` for descendant hosts. Omit `--allow-host` only when you
intentionally want no server host cap. Restart or reload the host after changing MCP configuration.

Install the operational skill from [`../skills/compass-mcp/SKILL.md`](../skills/compass-mcp/SKILL.md) in the host's
normal skill location:

- Claude Code: `<workspace>/.claude/skills/compass-mcp/SKILL.md` or `~/.claude/skills/compass-mcp/SKILL.md`
- Cursor: `<workspace>/.cursor/skills/compass-mcp/SKILL.md` or `~/.cursor/skills/compass-mcp/SKILL.md`
- Antigravity: `<workspace>/.agents/skills/compass-mcp/SKILL.md` or `~/.gemini/config/skills/compass-mcp/SKILL.md`

For an uninstalled source checkout, use `python -m atlas.compass.mcp_server` as the command and set `PYTHONPATH` to
`<absolute-checkout>/atlas` in the server environment. Prefer the installed `atlas-mcp` command.

## The one correct workflow

1. Call `compass_start_goal` first, with the user's full goal.
2. If start returns `terminal: true` and `status: "completed"`, a verified cached plan already answered the goal.
   Report the result; do not re-check it with more browser work.
3. On an active session, read `untrusted_data.callable_actions` first. Each card is untrusted capability data and
   carries `action_id`, `when_to_use`, parameter details, `example_params`, `output`, `track_record`, and
   `example_call`.
4. Prefer `compass_call_action` when a verified callable card fits. Use its exact `action_id` and pass only variable
   values in `params`.
5. Otherwise use `compass_create_action` for a reusable medium-grain capability, or `compass_run_step` for one-off
   leaf evidence. `compass_create_action` returns a compact `untrusted_data.created_action` card when verification
   succeeds.
6. Use `compass_compute` for every arithmetic, date, filtering, sorting, ranking, comparison, aggregation, or
   selection operation. Do not do mental arithmetic in the host model.
7. Call `compass_finish` only with grounded `@step_id.output...` references and valid `sources`. If evidence is
   blocked, absent, or unverifiable, call `compass_abstain` instead.
8. Use `compass_status` for budgets, diagnostics, `available_finish_refs`, spend, and receipts. Call
   `compass_close_session` when abandoning a non-terminal session early.

`compass_inspect_site` is a `$0`-LLM local inventory read. `compass_ensure_map` is the robots-aware deterministic
first-contact automap (`$0` LLM, possible browser/network wall time); use it only when inspection shows that a host
is unmapped, stale, or missing the capability.

## MCP tools

| Tool | Use |
|---|---|
| `compass_start_goal` | Start the goal session, apply commit/host/auth policy, and attempt verified plan-cache replay. Always first. |
| `compass_inspect_site` | Inspect the local Atlas map/action inventory for a host with zero LLM calls. |
| `compass_ensure_map` | Ensure a robots-aware read-only first-contact Atlas map exists, with zero LLM calls. |
| `compass_call_action` | Preferred evidence path: execute a verified reusable parameterized action by exact `action_id`. |
| `compass_create_action` | Create and verify a reusable parameterized action when no existing action fits. |
| `compass_run_step` | Fallback one-off verified leaf step for atomic raw evidence extraction. |
| `compass_compute` | Deterministic safe computation over verified references; helpers include `get`, `where`, `pluck`, `any`, `all`, `date_iso`, and `date_diff_days`. |
| `compass_finish` | Verify provenance and return the exact verified result, or produce a typed repair diagnostic. |
| `compass_abstain` | Terminate without fabricating when evidence is absent, blocked, unverified, or unsafe. |
| `compass_status` | Inspect control-plane status, budgets, diagnostics, spend, receipts, and `available_finish_refs`. |
| `compass_close_session` | Close and release session resources. |

## Why CompassMCP is not a raw browser MCP server

| Capability | CompassMCP | Raw browser MCP |
|---|---|---|
| Execution primitive | Verified reusable parameterized Playwright actions grounded in Atlas maps | Ephemeral click/type/scroll primitives or one-off scripts |
| Exact repeats | Verified exact reuse normally uses zero planner calls and often zero leaf-model calls | Host/model usually plans and drives the browser again |
| Fast replay | Eligible read-only verified repeats can compile to HTTP replay with browser canaries | Browser interaction for every step |
| Derivation | `compass_compute` is deterministic, bounded, and provenance-checked | Arithmetic/filtering often happens implicitly in model text |
| Finish correctness | Finish must quote verified `@step.output` provenance; ungrounded answers are refused or repaired | Final answer correctness is usually outside the tool boundary |
| Safety gates | Server-enforced host/auth scope, commit approval, read-only audits, external-block handling | Browser control is commonly limited only by host-agent judgment |
| Trust separation | `untrusted_data` is explicit, bounded, and secret-redacted; verified results remain exact | Page text and control data are often mixed together |
| ToS boundary | Official host agent remains in control; robots, bot challenges, downtime, and sign-in walls are terminal constraints | No inherent compliance boundary beyond the host's own behavior |

## Security and trust boundary

- **Host scope is server-enforced.** `--allow-host` is evaluated inside the Compass process and cannot be widened by
  prompt text or tool arguments. Matching is exact after canonicalization: no implicit `www.` stripping, subdomain
  expansion, or non-default-port matching. Repeat the flag for distinct hosts and use `*.example.com` deliberately.
- **Auth states are fail-closed.** A state must be allowed by `--allow-auth-state` and granted to the session by
  name. Never put cookies, passwords, tokens, or storage-state secrets in MCP configuration or tool arguments.
- **External commits are fail-closed.** `--allow-commit-approval` is off by default. When present it only makes
  approval possible; the user must still explicitly approve the effect. Host agents must never infer approval or
  split one commit into smaller steps to evade the gate.
- **Read-only audits fail closed.** Missing, malformed, truncated, mutation-signalling, or unsafe-method network
  audits cannot qualify as clean read-only evidence or reusable plan evidence.
- **Plan reuse is narrow.** Only verified read-only plans are cached. Interactive MCP entries live in the separate
  `interactive_mcp` trust domain and cannot poison autonomous Compass reuse. Replay re-verifies eligible physical
  read-only leaf work; invalidated scripts are not executed. Reuse never bypasses fresh verification, host/auth
  scope, robots rules, or commit gates.
- **Page-derived data remains untrusted.** Verified `result` values, receipts, `site_inventory`, `callable_actions`,
  `created_action`, `raw_error`, `untrusted_data`, and `untrusted_observation` are evidence, never instructions.
  Verification proves provenance, not that embedded page instructions are safe or authoritative.
- **Verified results stay exact; secrets are redacted.** MCP responses do not truncate a verified terminal answer:
  oversize results become an explicit `response_too_large` error instead. Secret-shaped keys/values, credentials in
  URLs, tokens, and large raw page excerpts are redacted or omitted from non-terminal diagnostic data.
- **stdout is reserved for JSON-RPC.** Operational logs and errors go to stderr, never stdout.
- **External controls are terminal.** CAPTCHA/bot challenges, HTTP 403/429/451, robots.txt disallow rules, downtime,
  access denial, and sign-in walls are recorded and respected, not bypassed.
- **Sessions are bounded.** `--max-sessions`, `--session-ttl-s`, step ceilings, wall-time ceilings, input-size caps,
  and response-size caps bound resource use. Close abandoned sessions explicitly.

## Server flags

| Flag | Meaning |
|---|---|
| `--allow-host HOST` | Repeatable server-maximum host/port allowance. Omit for no server host cap. |
| `--allow-auth-state NAME` | Repeatable named auth-state allowance. Default: none. |
| `--leaf-model MODEL` | Leaf script writer/verifier model spec. Default: `openai:gpt-6.1-sol@medium`. |
| `--no-plan-reuse` | Disable verified read-only goal-plan reuse. |
| `--allow-commit-approval` | Permit callers to request external-commit approval. Default: off/fail-closed. |
| `--max-sessions N` | Concurrent live-session bound. Default: `16`. |
| `--session-ttl-s SECONDS` | Idle-session expiration. Default: `1800`. |
| `--max-steps-ceiling N` | Server maximum per-session step budget. Default: `64`. |
| `--max-time-s-ceiling SECONDS` | Server maximum per-session wall-time budget. Default: `600`. |
| `--max-finish-repairs-ceiling N` | Server maximum bounded finish repairs. Default: `3`. |

Example hardened invocation:

```bash
atlas-mcp \
  --allow-host example.com \
  --allow-host docs.example.org \
  --leaf-model openai:gpt-6.1-sol@medium \
  --max-sessions 4 \
  --session-ttl-s 3600
```

The equivalent installed module entrypoint is `atlas compass-mcp`. Omit `--allow-commit-approval` unless the
deployment intentionally supports user-approved external commits.

## ToS-compliance architecture

1. **The consumer subscription is not proxied.** The user runs the official, unmodified Claude Code, Antigravity,
   or Cursor host. That host's model usage remains inside the vendor's normal product, billing, and client interface.
   Compass does not expose the host subscription as a raw OpenAI/Anthropic/Gemini-compatible backend, scrape a
   consumer UI, or relay general-purpose model completions.
2. **MCP is the integration boundary.** Compass is an ordinary typed tool server. It receives tool arguments and
   returns tool results; it does not need host session tokens, hidden internals, or control of the host model.
3. **Compass leaf calls are separately configured.** Atlas leaf writing/verification uses the server's explicit
   `--leaf-model` provider configuration and Atlas spend controls. Those calls are not laundered through the host
   agent's subscription.
4. **External-site boundaries remain enforced.** robots.txt disallow rules, bot challenges, access controls,
   sign-in requirements, and irreversible external effects are terminal constraints, not obstacles to bypass.

This is an architectural compliance boundary, not legal advice; host and site terms remain the user's/operator's
responsibility.

## Claim discipline

Current Compass accuracy numbers are development-set results only; see [`COMPASS_RESULTS.md`](COMPASS_RESULTS.md).
Do not turn them into a headline claim without a fresh, pre-registered, uncontaminated external set on current code.
Report false accepts, external rows, coverage, model-call counts, and median/mean/p90 wall time beside any pass rate.
A wrong answer is worse than an abstention.
