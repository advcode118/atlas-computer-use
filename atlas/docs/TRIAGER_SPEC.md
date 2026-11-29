# Atlas Agent Triager / Harness — Architecture & Provider Spec

> [!IMPORTANT]
> **Status: Prep / Design Only.** No harness code will be written until [Triage Harness Readiness for Web Problems](t3-thread://v2/491cd572-3d1b-48a0-a55a-a38b913dd826/53151be2-7874-46b2-a652-15916bc40e52) signals completion (`GO`) with its finalized `StepSpec` / `ExecutionReceipt` / `solve_step` contract and commit SHA.

## 1. Product Goal

Build a general-purpose, fast, accurate **Agent Triager / Harness** (`atlas/atlas/triager/`) on top of Atlas's verified leaf execution engine. Given an arbitrary multi-step natural-language goal (spanning 1 to 6+ browser actions, multiple sites, intermediate reasoning, forms/AJAX, and conditional branching), the triager:

1. **Inspects known capability state first** — checks the Atlas `store` for existing maps, verified actions (`actions.catalog`), and reusable script shapes per target site/host.
2. **Makes smart reuse-vs-map decisions**:
   - If a target site already has a fresh active map and matching callable action / verified script shape, reuse it directly (`0` or `1` small model calls, warm browser or HTTP replay).
   - If a target site is unmapped (or its map is stale/missing required templates), trigger Atlas first-contact mapping (`automap` / `nollm_map`) on demand before executing leaf steps.
3. **Decomposes & dynamically plans with reasoning in between** — uses a higher-level reasoning model (configurable across subscription CLI backends AND API keys) in a **Plan -> Execute -> Observe/Reason -> Replan/Synthesize** loop:
   - Splits complex goals into atomic, map-grounded leaf `StepSpec`s.
   - Executes independent leaf steps in parallel when safe (bounded concurrency, per-site cap), and chains dependent steps sequentially (passing verified outputs from Step $k$ into Step $k+1$).
   - Runs pure **in-loop reasoning / computation steps** (filtering, ranking, arithmetic, cross-site comparison, conditional branching) explicitly in Python/model workspace over verified receipts — never guessing unverified web facts from parametric memory.
4. **Enforces safety & grounding end-to-end**:
   - **External commit gate**: Any step or goal involving irreversible external mutations (buying, paying, deleting, sending, submitting orders/bookings) is classified `effect_class="external_commit"` and **refused / paused with `status="approval_required"`** unless `commit_approved=True` is explicitly provided by the caller.
   - **No hallucination / clean abstention**: If a leaf step reports `not_found`, `blocked`, or `abstained`, the triager never fabricates values; it either tries one valid alternative path (e.g., another page/search) or returns a clean `not_found` / `abstained` outcome with full receipt evidence.
   - **Zero task-specific overfitting**: Prompts, heuristics, and decomposition logic are 100% domain-agnostic (no hardcoded URLs, selectors, site names, or eval-task branching).

---

## 2. Subscription-First + API-Key Provider Architecture (`atlas/atlas/providers.py`)

A first-class design requirement is supporting **both local subscription CLIs AND API keys** seamlessly, with explicit cost/latency/usage tracking and pluggable provider selection via CLI flags or config (`--provider`, `--model`, `--effort`, `--triager-model`, `--leaf-model`).

```mermaid
flowchart LR
    T["Triager / Leaf Caller"] --> R["ProviderRegistry"]
    R -->|"billing: subscription"| DEV["Devin CLI Backend\n(devin --process-model in-process --print)"]
    R -->|"billing: subscription"| CLD["Claude CLI Backend\n(claude -p --tools '' --output-format json)"]
    R -->|"billing: subscription/stored"| OPC["OpenCode CLI Backend\n(opencode run --format json --archived)"]
    R -->|"billing: api"| OAI["OpenAI Responses API\n(existing llm.py + hard-capped ledger)"]
    R -->|"guard"| BG["Budget & Quota Guard\n($25 OpenAI cap + per-provider ledger)"]
```

### Verified Local Subscription & API Backends (Windows)

> [!CAUTION]
> **Hard Provider Routing Rule:** `devin_cli` / `acpRegistry_devin` MUST ONLY ever be used for **SWE-2.1** (`swe-2-1-medium` / `swe-2-1-high` / `swe-2-1-xhigh`, **standard speed only** — never ultrafast/lightning, and NEVER other models like Opus/Neon/Sol on Devin). Claude Opus 5.5 MUST run through the user's **Claude subscription** (`claudeAgent` / `claude` CLI).

| Backend | Auth / Plan | Allowed Models for 5-Model Matrix | Headless Invocation | Telemetry |
|---|---|---|---|---|
| **`devin_cli`** | Devin Max (`devin auth status`: logged in) | **SWE-2.1 ONLY** (`swe-2-1-medium`, `swe-2-1-high`, `swe-2-1-xhigh`, standard speed, **Free**) | `devin --process-model in-process --model swe-2-1-xhigh --respect-workspace-trust false --verbosity 0 --prompt-file <f> --export <e> --print` | Exact `prompt_tokens`, `completion_tokens`, `cached_tokens` via ATIF-v1.7 export + wall time |
| **`claude_cli`** | Claude Pro (`claude auth status`: `claude.ai`) | `claude-opus-5-5` (`opus`), `claude-sonnet-5-5` (`sonnet`) | `claude -p --model <id> --tools "" --output-format json --no-session-persistence --strict-mcp-config --setting-sources ""` | Exact `total_cost_usd` & token usage JSON envelope |
| **`antigravity`** | Antigravity subscription (T3 Code `antigravity` provider / `agy`) | `gemini-4-neon`, `gemini-4-hydrogen` | Antigravity / T3 provider bridge (or `agy -p --model ... --output-format json` when signed in) | Wall time + usage |
| **`opencode_cli`** | Stored OpenAI auth (`opencode auth list`) | `openai/gpt-6.1-sol`, `openai/gpt-6.2-sol` (subscription/stored) | `opencode run --model <id> --format json --archived` | JSON output stream |
| **`openai_api`** | `~/.cu-optimisation/openai.key` | `gpt-6.1-sol`, `gpt-6.2-sol`, `gpt-6-luna` ($25 hard run cap) | `atlas.llm.call()` (hard-capped file-locked ledger) | Exact USD + tokens + cached tokens |

### Unified `ModelSpec` & Routing Policy

- Format: `[provider:]model[@effort]` (e.g., `claude:claude-opus-5-5`, `devin:swe-2-1-xhigh`, `antigravity:gemini-4-neon`, `antigravity:gemini-4-hydrogen`, `opencode:openai/gpt-6.1-sol`, `openai:gpt-6.1-sol@medium`, or bare aliases `sol`, `opus`, `neon`, `hydrogen`, `swe-2.1`).
- **Hard provider enforcement in code**: `devin_cli` rejects any model outside `{swe-2-1-medium, swe-2-1-high, swe-2-1-xhigh}` (standard speed only — never ultrafast/lightning, never Opus/Neon/Hydrogen/Sol).
- **Auto-preference order**:
  1. Explicit provider prefix if supplied (`claude:...`, `devin:...`, `antigravity:...`, `opencode:...`, `openai:...`).
  2. Subscription-first routing per model family (`opus` -> `claude_cli`, `swe-2.1` -> `devin_cli`, `neon`/`hydrogen` -> `antigravity`, `sol` -> `opencode_cli` or `openai_api`).
  3. Clean fallback to `openai_api` (or configured API key) when a subscription CLI is unavailable/rate-limited, with explicit provenance recorded in every run receipt (`provider`, `billing_mode: "subscription" | "api"`, `model`, `latency_s`, `usd`, `tokens`).
- **Separate triager vs leaf models**:
  - `--triager-model` (higher-level reasoning/planning/synthesis model: `claude:claude-opus-5-5`, `antigravity:gemini-4-neon`, `antigravity:gemini-4-hydrogen`, `devin:swe-2-1-xhigh`, `opencode:openai/gpt-6.1-sol` / `openai:gpt-6.1-sol`).
  - `--leaf-model` (Atlas script writer / verifier model, default `gpt-6.1-sol` via API or subscription).

---

## 3. Core Triager Execution Loop (`atlas/atlas/triager/`)

Proposed clean, disjoint module breakdown (ready for parallel Neon Swarm workers once the readiness thread signals GO):

| Module | Ownership | Responsibilities |
|---|---|---|
| `atlas/atlas/providers.py` | Provider & subscription layer | `ModelSpec`, `ProviderRegistry`, `devin_cli` / `claude_cli` / `opencode_cli` / `openai_api` adapters, JSON-only prompting, Windows-safe temp handling, unified `LLMResponse`, hard budget/quota guard |
| `atlas/atlas/triager/models.py` | Data contracts | `GoalSpec`, `TriagerAction` (`inspect_site`, `ensure_map`, `run_step`, `compute`, `finish`, `abstain`, `request_approval`), `StepTrace`, `TriagerResult` |
| `atlas/atlas/triager/site_registry.py` | Map & action discovery | Inspect `store` for existing active maps & verified script shapes; summarize callable actions (`actions.catalog` + `lookup`) concisely for the planner; trigger `automap` / `nollm_map` only when unmapped or stale |
| `atlas/atlas/triager/safety.py` | Policy & commit gate | Pre-execution static/semantic check for external commits (payment/purchase/delete/send/confirm) when `commit_approved=False`; URL/host guard; loop/step-budget guard |
| `atlas/atlas/triager/engine.py` | Core Plan-Execute-Reason loop | Iterative triage loop (bounded turns/steps): plan next action(s) -> execute batch of independent leaf `solve_step` calls or `ensure_map` -> execute safe deterministic Python/expression `compute` helper for exact arithmetic/sorting -> observe receipts -> verify grounding -> finalize structured JSON `TriagerResult` |
| `atlas/atlas/triager/cli.py` (wired into `atlas/atlas/cli.py`) | CLI & programmatic API | `atlas triage "<goal>" [--triager-model ...] [--leaf-model ...] [--json-out ...]` |
| `atlas/eval/triager/` | Locked eval & 5-model bench runner | Copy of locked `triager_eval_v1.json` + `.sha256`, `triager_grader.py`, `run_triager_eval.py` (full 18-task suite + 6-task 5-model matrix with median/mean/p90 wall time, accuracy, false accepts, model calls, map-reuse vs automap stats, spend) |

### Key Design Decisions to Avoid Common Failure Modes

1. **Deterministic Computation Tool (`compute`)**: LLMs frequently make subtle floating-point or multi-item sorting/sum mistakes (differences of prices, ratios, ranking several groups). A safe, AST-restricted arithmetic/sorting/aggregation tool (`sum`, `min`, `max`, `round`, `sorted`, arithmetic over extracted receipt values) removes those errors without depending on any domain.

> Claim discipline: `triager_eval_v1` was inspected while the harness was designed, so it is a **development set**. A headline accuracy claim needs a fresh, pre-registered set (see `AGENTS.md`).
2. **Smart Map-Reuse vs Automap**:
   - Before calling any leaf step on host $H$, `site_registry.inspect_site(H)` reports: `mapped: bool`, `map_version`, `templates_summary`, `callable_actions_count`, `verified_shapes_count`.
   - If `mapped=True`, the triager reuses the existing map & actions immediately (0 mapping latency).
   - If `mapped=False`, `ensure_map(H, start_url)` runs Atlas's fast zero-model automap ONCE per host (cached for all subsequent steps on $H$!).
3. **Structured Step Context & Bounded Receipts**:
   - Each leaf `solve_step` returns a typed `ExecutionReceipt` (from the readiness thread's contract).
   - The triager feeds compact, structured receipt summaries (status, `final_url`, typed `output`/`answer`, `verifier_quote`, error class) back into the next planning turn so context stays fast and crisp even on 6-step workflows.
4. **Grounded Synthesis Verification**:
   - Before emitting `status="completed"`, the triager checks that every required target host was actually touched by an `ok` receipt and no receipt returned an unresolved error needed for the answer. If evidence is missing or an entity wasn't found, it abstains cleanly instead of hallucinating.
5. **Overnight Budget & Stop-Condition Guard**:
   - Dedicated OpenAI run ledger (`ATLAS_LEDGER=~/.cu-optimisation/openai-spend-triager-20261129.json`, `ATLAS_CAP_USD=25.0`) — never modifies existing ledgers.
   - Tracks cumulative OpenAI spend, Devin/Claude/AGY call counts, and respects all user stop conditions (`OpenAI <= $25`, `AGY weekly >= 5%`, `Claude Code weekly >= 60%`).
