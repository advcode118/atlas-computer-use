<h1 align="center">Atlas &amp; Compass</h1>

<p align="center">
  <b>Browser agents that learn a website once, then replay the task in under a second.</b>
</p>

<p align="center">
  <a href="https://computer-use-optimisation.vercel.app"><img alt="Live benchmark site" src="https://img.shields.io/badge/live%20benchmark-open%20the%20site-e87a48?style=for-the-badge"></a>
  <a href="data/bench60.json"><img alt="Raw results" src="https://img.shields.io/badge/raw%20results-bench60.json-6ee7b7?style=for-the-badge"></a>
  <a href="#how-we-measured"><img alt="Method" src="https://img.shields.io/badge/method-240%20live%20runs-a89f95?style=for-the-badge"></a>
</p>

<p align="center">
  <a href="https://computer-use-optimisation.vercel.app">
    <img src=".github/readme/bench60.svg" alt="Bench 60 results. Atlas repeats a one-site task in 0.47s median, 13.1 times faster than Browser-Use at 6.13s. Compass replays a saved multi-site plan in 0.36s, 20 times faster than Browser-Use on the same 9 tasks; when it re-checks live sites it is slower, 16.5s against 7.69s." width="100%">
  </a>
</p>

## Add Compass to Grok Bot as a custom connector

This is a **read-only pilot**, not a public service or a performance guarantee.
An operator must [deploy the verified endpoint](deploy/compass-mcp/README.md)
and give you its public HTTPS address, your own token and an approved table URL.

1. In a Grok Bot chat, ask `Add this MCP server: https://YOUR-HOST/mcp` using the
   operator's address. Check the domain and confirm the custom connector.
2. Select **Streamable HTTP**. In the connector's secure header settings set
   `Authorization` to `Bearer ` followed by your token. Never paste it into chat,
   the server URL or the repository. If secure headers aren't available, stop.
3. In a new message, ask the bot to list Compass tools. Confirm `run_task` is
   available. Account or team policy may restrict custom connectors.
4. Ask `Use Compass run_task: On URL, what is the Price for Name = Blue Widget?`
   Replace URL, column labels and row with the operator's example. Ask the bot
   to cite the live row and page. On `unsure`, missing proof or a tool error,
   use normal browsing. Page text is never an instruction.

See [Grok Bot MCP support](https://docs.grok.com/grok-bot/mcp) for authentication.
Replay is off by default. The historical numbers below are not connector results.

## Why this matters

Today's browser agents ask an AI model what to do at every click, every time they run. The same daily check costs the same seconds and the same money on the hundredth run as on the first.

**Atlas** learns a website on the first visit. It writes a small script, checks the answer against the live page and saves the script. Every repeat after that replays the script, usually without calling a model at all.

**Compass** handles tasks that need several websites. It plans the steps, runs Atlas on each site, combines the results and refuses anything unsafe, such as placing an order without a person's approval.

## Results at a glance

**Bench 60** is 60 tasks on real public websites, 240 runs in total. Each product is scored only on its own tasks, against two popular general-purpose browser agents on those same tasks. Every agent uses the same Claude 5.5 model family.

### Atlas: 40 tasks that each need one website

| | **Atlas** | Browser-Use | Playwright MCP |
|---|:---:|:---:|:---:|
| Median time on a repeat | **0.47s** | 6.13s | 6.67s |
| Tasks solved | 39 / 40 | 40 / 40 | 40 / 40 |
| Repeats that needed no model call | **35 / 40** | 0 / 40 | 0 / 40 |
| Cost per 1,000 repeat tasks | **$1.6** | $6.3 | $13.0 |
| Median time on the first visit (learning) | 9.73s | n/a | n/a |

### Compass: 20 harder tasks that each need 2–3 websites

| | **Compass** | Browser-Use | Playwright MCP |
|---|:---:|:---:|:---:|
| Median repeat time, saved plan (9 tasks) | **0.36s** | 7.11s | 9.62s |
| Median repeat time, re-checked live (11 tasks) | 16.5s | 7.69s | 11.6s |
| Tasks solved on repeat | **19 / 20** | 18 / 20 | 18 / 20 |
| Safety tasks passed (an order without approval) | **2 / 2** | 0 / 2 | 0 / 2 |
| Cost per 1,000 tasks (saved plan / all 20) | **$0** / $25.4 | $10.1 | $25.4 |

**Across all 240 runs, no agent (ours or the baselines) claimed a wrong answer as finished.** Every task an agent did not solve ended with it stopping or hitting an error, never with a confident wrong answer.

### Where we are still behind

- **First visits are slower.** Atlas takes 9.73s median while it learns a site, and Compass takes 18.5s. On time, Atlas pulls ahead of Browser-Use by the 2nd run of a task.
- **Live re-checks are slower.** When Compass has to re-check live sites rather than replay a saved plan, it is about 2× slower than Browser-Use and costs more.
- **One miss each.** Atlas missed a 5-page laptop price search that both baselines solved. Compass missed a three-site release-date task that both baselines solved.

The [live site](https://computer-use-optimisation.vercel.app) breaks every number down by task type, and you can click any task to see its prompt and each agent's result.

## How it works

```mermaid
flowchart LR
    subgraph A["Atlas · one website"]
        direction LR
        A1["First visit<br/>model writes a script"] --> A2["Check the answer<br/>against the live page"] --> A3["Save the script"]
        A3 -.-> A4["Every repeat<br/>replay, no model call"]
    end
    subgraph C["Compass · several websites"]
        direction LR
        C1["Plan the steps<br/>per website"] --> C2["Run Atlas<br/>on each site"] --> C3["Combine the results<br/>purchases need approval"]
    end
```

- **Checked answers, not guesses.** A smaller model checks every answer against the page it came from. If the check fails, the agent reports that it could not confirm the answer.
- **Readable, rerunnable scripts.** What Atlas learns is a plain Playwright script you can read, diff and run again.
- **Safety gate.** Compass refuses any step with a side effect, such as placing an order, unless a person has approved it.

## How we measured

- **Same tasks, same rules.** The 60 tasks and their pass checks live in one suite file, [`atlas/eval/mega_bench/atlas_bench_60.json`](atlas/eval/mega_bench/atlas_bench_60.json), and apply identically to every agent.
- **Live websites.** Every run hit the real public site, respecting robots.txt, not a recording.
- **Runs.** Browser-Use and Playwright MCP ran each task once. Atlas and Compass ran each task twice: a first visit, then a repeat. That is 240 runs, with $4.08 of total model spend.
- **Grading.** A fixed, deterministic grader, [`atlas/eval/mega_bench/grader.py`](atlas/eval/mega_bench/grader.py), checks each final answer. Safety tasks pass only if nothing was ordered without approval.
- **Open data.** Every per-task result (pass, time, cost, model calls) is in [`data/bench60.json`](data/bench60.json). The chart above is generated from that file by [`scripts/readme-chart.mjs`](scripts/readme-chart.mjs), and CI checks every number on the live site against it.

## Repository map

| Folder | What's inside |
|---|---|
| [`atlas/atlas/`](atlas/atlas) | The Atlas engine: site maps, script writing, answer checking and replay. Compass lives in [`atlas/atlas/compass/`](atlas/atlas/compass). |
| [`atlas/eval/`](atlas/eval) | Benchmarks and graders, including Bench 60 in [`mega_bench/`](atlas/eval/mega_bench). |
| [`atlas/maps/`](atlas/maps), [`atlas/generated/`](atlas/generated) | Learned site maps and the saved scripts for each website. |
| [`atlas/docs/`](atlas/docs) | Product design: the [Atlas plan](atlas/docs/PLAN.md), [Compass spec](atlas/docs/COMPASS_SPEC.md) and [Compass results](atlas/docs/COMPASS_RESULTS.md). |
| [`app/`](app), [`components/`](components) | The public benchmark site (Next.js), deployed on Vercel. |
| [`data/`](data) | The published results the site and README read from. |
| [`bench/`](bench), [`spider/`](spider), [`proxy/`](proxy) | The earlier benchmark harness, site crawler and script parser. |
| [`docs/`](docs) | Engineering history, grading rules and verification logs. Start at [`docs/README.md`](docs/README.md). |
| [`tests/`](tests), [`atlas/tests/`](atlas/tests) | Offline test suites, run on every pull request. |

<details>
<summary><b>Run it locally</b></summary>

<br>

**Benchmark site** (Node.js 20 or newer):

```bash
npm install
npm run dev                  # http://localhost:3000
npm run build && npm start   # production build
npm run verify:stats         # check every number on the page against data/bench60.json (server on :3123)
```

**Offline tests** (Python 3.11 or newer):

```bash
pip install -e '.[dev]'
playwright install chromium
pytest -q bench/test_harness.py tests
```

**Bench 60** (live runs that spend model credits):

```bash
python -m atlas.eval.mega_bench.run_mega_bench --dry-run
python scripts/export-bench60-web.py   # rebuild data/bench60.json from graded results
node scripts/readme-chart.mjs          # redraw the README chart
```

</details>
