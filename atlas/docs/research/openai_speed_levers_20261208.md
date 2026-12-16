# OpenAI Responses API speed levers — research notes, 8 Dec 2026

Sources read on 8 Dec 2026:

- Fast mode: https://developers.openai.com/api/docs/guides/fast-mode
- Flex processing: https://developers.openai.com/api/docs/guides/flex-processing
- Prompt caching: https://developers.openai.com/api/docs/guides/prompt-caching
- Streaming responses: https://developers.openai.com/api/docs/guides/streaming-responses
- Responses create reference: https://developers.openai.com/api/reference/resources/responses/methods/create
- Responses streaming-event reference: https://developers.openai.com/api/reference/resources/responses/streaming-events
- Pricing: https://developers.openai.com/api/docs/pricing
- Latency optimization: https://developers.openai.com/api/docs/guides/latency-optimization
- Ultrafast mode (not implemented here): https://developers.openai.com/api/docs/guides/ultrafast-mode

## Service tier / Fast mode / Flex

Exact request parameter: top-level `service_tier` on `POST /v1/responses`.

The create reference lists `"auto"`, `"default"`, `"flex"`, `"scale"`, `"priority"`, `"fast"`, and
`"ultrafast"` as the schema values. The behavior documented for the values relevant here is:

- omitted or `"auto"`: use the project service tier, normally `"default"` unless the project is configured otherwise.
- `"default"`: Standard pricing and performance.
- `"fast"`: Fast mode. `"priority"` is the old name and is accepted with the same behavior for supported models;
  Priority processing was renamed Fast mode on 30 Jul 2026.
- `"flex"`: Flex processing, slower/asynchronous-tolerant, priced at Batch rates for models where still supported.

The response object has a top-level `service_tier` field. OpenAI documents it as the tier actually used, and it may
differ from the request value. Fast-mode ramp limiting can downgrade a Fast request to standard speed and Standard
rates; that response contains `service_tier: "default"`. The Fast guide says GPT-5.6 and earlier report `"priority"`
whether the request said `"fast"` or `"priority"`; both names have the same price multiplier, so the ledger treats
them identically.

Fast mode is a per-token premium. For the models Atlas uses, the 8 Dec 2026 pricing page shows exactly 2x Standard
for every token class:

| model | tier | input | cached input | 30m write | 12h write | output |
| --- | --- | ---: | ---: | ---: | ---: | ---: |
| gpt-6.1-sol / gpt-6.2-sol | Standard | $2.00/M | $0.10/M | $2.50/M | $5.00/M | $10.00/M |
| gpt-6.1-sol / gpt-6.2-sol | Fast/priority | $4.00/M | $0.20/M | $5.00/M | $10.00/M | $20.00/M |
| gpt-6-luna | Standard | $0.10/M | $0.01/M | $0.125/M | $0.25/M | $0.50/M |
| gpt-6-luna | Fast/priority | $0.20/M | $0.02/M | $0.25/M | $0.50/M | $1.00/M |

Flex is exactly 0.5x Standard for `gpt-6.1-sol` and `gpt-6-luna` (input, cached input, cache writes, and output).
Flex is explicitly unavailable on `gpt-6.2-sol`; the guide says it is being wound down and will not be added to new
models. Flex can return `429 Resource Unavailable`, which OpenAI says is not charged. SDK guidance is to use long
timeouts (the examples use 15 minutes).

`scale` is contractual and has no public per-token price in the pricing table. `ultrafast` is a separate
access-controlled tier, documented primarily for WebSocket use, with model/time-dependent promotional pricing for
GPT-6.2 Sol. Atlas does not accept either value in `ATLAS_OPENAI_SERVICE_TIER`; if one appears in a response, its
usage is not priceable from the public table and must remain unreconciled rather than be under-counted.

## Prompt caching

### Request fields

Exact top-level fields on `POST /v1/responses`:

- `prompt_cache_key`: optional string/null. OpenAI describes it as replacing the `user` field for cache optimization.
  On GPT-5.6+ it is optional and mainly separates cache accounting by customer/user/workspace; on earlier models a
  stable key also helps route related requests to the same cache. Keys do not pin or guarantee a cache hit.
- `prompt_cache_options`: optional object. Relevant fields:
  - `mode`: `"implicit"` (default) or `"explicit"`.
  - `ttl`: `"30m"` (default) or `"12h"`, the minimum lifetime applied to every implicit breakpoint and every explicit
    breakpoint without its own TTL.
  - `prewarm`: optional boolean; prepares cache without generating output.
  - `comparison_response_id`: optional diagnostics field.
- `prompt_cache_breakpoint`: optional object on a supported content block inside an input message:
  `{"mode": "explicit", "ttl": "30m"|"12h"}`. `ttl` is optional and inherits `prompt_cache_options.ttl`. It marks
  the exact end of a reusable prefix; the boundary is not rounded to a token block.

In implicit mode OpenAI creates one implicit breakpoint and can also write up to the latest three explicit
breakpoints. In explicit mode OpenAI creates no implicit breakpoint and writes up to the latest four explicit
breakpoints. With explicit mode and no explicit breakpoints, the request does not use prompt caching or create cache
writes. Each request can write at most four breakpoints.

A prefix must meet the minimum cacheable length before it can be cached. For GPT-5.6 and later that minimum is
1,024 tokens. The entire rendered prefix must match up to a lookup boundary.

Important layout fact: top-level `instructions` cannot contain an explicit breakpoint. The prompt-caching guide says
models starting with GPT-6.2 append top-level instructions after `input`, beyond eligible cache breakpoints, and
bill those instruction tokens at the uncached input rate on every request. To make reusable instructions cacheable,
put them in a `developer` message at the beginning of `input`; for an explicit boundary use an `input_text` block
with `prompt_cache_breakpoint`.

### Cache-write billing in `usage`

Responses usage has:

```text
usage.input_tokens
usage.input_tokens_details.cached_tokens
usage.input_tokens_details.cache_write_tokens
usage.input_tokens_details.cache_write_tokens_details.ttl_30m_tokens
usage.input_tokens_details.cache_write_tokens_details.ttl_12h_tokens
usage.output_tokens
```

`ttl_30m_tokens` and `ttl_12h_tokens` do not overlap and sum to `cache_write_tokens`. `cached_tokens` counts billed
reads and excludes tokens charged as writes. Ordinary input tokens are:

```text
input_tokens - cached_tokens - cache_write_tokens
```

Cache writes are total token rates, not surcharges on top of uncached input. The write multipliers are:

- `"30m"`: 1.25x the uncached input-token rate.
- `"12h"`: 2.5x the uncached input-token rate.

The cached-read rate is unchanged by lifetime. Fast/Flex multiply the write and read rates in the same way as input
and output rates. If the detailed lifetime breakdown is absent or malformed, a conservative ledger must either reject
the usage as unpriceable or count unapportioned writes at the higher 12h rate; it must not silently use the cheaper
30m rate.

## Streaming Responses

Exact request parameter: top-level `stream: true` on `POST /v1/responses`. The transport is server-sent events.
`stream_options` currently only controls `include_obfuscation`; unlike Chat Completions, Responses streaming does not
need an `include_usage` stream option because the terminal `response.completed` event carries the full response
object, including `usage`, when generation completes.

Important event `type` names from the streaming guide/reference include:

- lifecycle: `response.created`, `response.in_progress`, `response.completed`, `response.failed`,
  `response.incomplete`, and `error`
- output assembly: `response.output_item.added`, `response.content_part.added`, `response.output_text.delta`,
  `response.output_text.done`, `response.content_part.done`, `response.output_item.done`
- other output types: refusal deltas/done, function-call argument deltas/done, file-search and code-interpreter events

For plain text aggregation, `response.output_text.delta` carries the incremental string in `delta`;
`response.output_text.done` carries that text item's complete `text`; `response.completed` carries the completed
response object in `response`, including `status`, `service_tier`, `output`, and `usage`. SSE frames may include an
`event:` line with the same semantic event name, but the typed `data` payload is the authoritative object shape.

Streaming reduces time-to-first-token but does not itself reduce token cost. The latency guide defines TTFT as the
time from sending the request until the first nonempty `response.output_text.delta`, and end-to-end latency as the
time until the complete result.

## Implementation mapping in this branch

Most levers are opt-in. Verifier-tagged calls are the one measured exception: they default to explicit cache mode
with no breakpoints because the v6 cold ledger showed zero verifier cache hits while every large evidence payload
paid cache-write rates. That request keeps the same instructions/input roles and only disables cache reads/writes;
set `ATLAS_OPENAI_PROMPT_CACHE_MODE_VERIFIER=legacy` to restore the old implicit-cache behavior. With no environment
variables, untagged and non-verifier request bodies remain byte-identical to the previous implementation.

- `ATLAS_OPENAI_SERVICE_TIER`: one of `fast`, `priority`, `flex`, `default`, `auto`.
- `ATLAS_OPENAI_SERVICE_TIER_<STAGE>`: stage-specific override. The stage comes from the ledger `tag` prefix before
  `:`, normalized to uppercase/underscores. Aliases include `PLAN`/`PLANNER`, `SCRIPT`/`WRITE`/`WRITER`, and
  `VERIFY`/`VERIFIER`; for example `ATLAS_OPENAI_SERVICE_TIER_PLANNER=fast` overrides the global value for
  `tag="plan:<task>"`.
- `ATLAS_OPENAI_PROMPT_CACHE_KEY`: exact string sent as `prompt_cache_key`.
- `ATLAS_OPENAI_PROMPT_CACHE_TTL`: `30m` or `12h`, sent as `prompt_cache_options.ttl`.
- `ATLAS_OPENAI_PROMPT_CACHE_EXPLICIT=1`: moves nonempty `system` instructions into a leading developer `input_text`
  block, marks that block with `prompt_cache_breakpoint: {"mode": "explicit"}`, and sends
  `prompt_cache_options.mode: "explicit"` so the stable system prefix is actually eligible for cache writes.
- `ATLAS_OPENAI_PROMPT_CACHE_MODE` / `ATLAS_OPENAI_PROMPT_CACHE_MODE_<STAGE>`: `legacy`, `system`, or `off`.
  `legacy` is implicit caching; `system` is the explicit system-prefix breakpoint above; `off` is explicit mode
  without breakpoints, which performs no cache reads or writes.
- `ATLAS_OPENAI_STREAM=1`: sends `stream: true`, consumes SSE, invokes the optional `on_text_delta(delta)` hook for
  each text delta, and returns the normal `llm.call` result shape using the terminal response object where available.
