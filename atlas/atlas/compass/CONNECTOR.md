# Compass connector and memory

*The Compass MCP server (`compass/mcp_server.py`) offers these nine tools only when it is started with `--lookup-tools`. By default agents use `act_start`, `act_step` and `act_done` for lookups too.*

The client's model reasons. This process does not. It exposes nine MCP tools over streamable HTTP. A bearer token and a per-token rate limit sit in front. Idle browser sessions are closed.

Memory is a SQLite file (`COMPASS_MCP_MEMORY`, or `~/.atlas/compass-memory.sqlite`). The same methods can later sit on a hosted database. Skills and site maps are versioned. Each row records provenance: run id, git commit, and `model: none`.

A skill stores steps and input slots, not an answer. `find_skill` ranks skills for one site by the identifying words shared with the question. A score of zero returns nothing. `run_skill` opens the live page, fills the slots, and keeps an answer only when that page still satisfies the check. A counted answer is the live count. Any other answer must appear in the page text. Otherwise the result is `unsure`, the skill is marked stale, and the failure is stored.

Lookups do not loosen Compass grounding. `external_commit_intent` still blocks a control whose name is a purchase or a booking, and checkout, payment, cart, and booking paths are refused.
