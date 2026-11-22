/**
 * All Atlas copy and measured numbers live here. Edit this file to update the site.
 * Every figure is from atlas/LOG.md or atlas/eval/results/*.md — nothing is invented.
 * Tags: "measured" = verified in a logged run; "partial" = the run was cut short;
 * "speculative" = small n / one rep, says so next to it.
 */

export const REPO = "https://github.com/advcode118/alexs-computeruseoptimisation";

export type Tag = "measured" | "partial" | "speculative" | "history";

export const TAG_LABEL: Record<Tag, string> = {
  measured: "measured",
  partial: "partial run",
  speculative: "speculative",
  history: "earlier arm",
};

export const HERO = {
  kicker: "atlas · site-map runtime · prototype, local only",
  line1: "Map the site once.",
  line2: "Run every task in milliseconds.",
  dek: "An agent that re-reads every page on every task pays for attention it already bought. Atlas pays once per site: the first visit builds a versioned map — page templates, the connectors between them, actions pinned to grounded selectors, and any JSON endpoint under the page. A later task is a lookup, one small planner call, and generated Playwright.",
  stats: [
    { value: "1–7 ms", label: "action lookup on a mapped site — no model call" },
    { value: "0.73 s", label: "median exact replay, warm worker + HTTP tier" },
    { value: "$0.002", label: "to map a small site with the cheapest labeller" },
    { value: "0", label: "false accepts in 382 bench rows — every failure abstained" },
  ],
};

export const PIPELINE = [
  {
    id: "map",
    title: "Once per site",
    price: "$0.002–0.72 measured",
    intro: "The first visit builds the map. Read-only: no POST forms submitted, nothing bought, posted or followed.",
    steps: [
      { n: "crawl", body: "Up to ~60 pages. DOM digest + network capture; GET search boxes probed with neutral terms." },
      { n: "cluster", body: "Pages grouped into templates by URL shape × DOM skeleton. Connectors come from the link graph — no model." },
      { n: "label", body: "One sub-agent call per template names elements and picks from candidate selectors the browser produced." },
      { n: "verify", body: "Each selector is re-checked on a held-out page: kept, relaxed, or dropped. The model never saw it." },
      { n: "store", body: "Immutable version N in SQLite + FTS index. A candidate goes active only when verification passes." },
    ],
  },
  {
    id: "task",
    title: "Every task",
    price: "1–7 ms lookup + ~1 call",
    intro: "The map turns a task into a lookup, a plan, and code that writes itself.",
    steps: [
      { n: "lookup", body: "FTS5 over actions + a URL→template regex. Milliseconds, no model." },
      { n: "plan", body: "One small call picks actions + parameters — or zero calls when a verified script or a regex slot-fill matches." },
      { n: "generate", body: "Deterministic codegen, or a model-written script grounded in map selectors, checked in code and by a verifier." },
      { n: "run", body: "Playwright. A verified script is filed by (site, template, shape) and replays with 0 model calls." },
    ],
  },
  {
    id: "drift",
    title: "On drift",
    price: "re-map only what broke",
    intro: "Silent staleness is worse than a wrong answer. Every action checks its expectations at run time.",
    steps: [
      { n: "check", body: "A fresh instance is fingerprinted: action selectors, DOM skeleton, endpoint JSON shapes." },
      { n: "verdict", body: "Each template: fresh · drift · broken. Broken means broken — the run fails loudly, never guesses." },
      { n: "heal", body: "Only broken templates re-map into version N+1; the rest copy over unchanged. Per-template diff reported." },
      { n: "rollback", body: "Roll back by moving a pointer. Re-mapping invalidates the site's saved scripts." },
    ],
  },
];

export type ArmRow = {
  arm: string;
  model: string;
  pass: string;
  median: string;
  p90: string;
  cost: string;
  calls: string;
  fa: string;
  ours: boolean;
  note?: string;
};

export const SCOREBOARD: { caption: string; cols: string[]; rows: ArmRow[]; footnotes: string[] } = {
  caption:
    "CU dev3 — 40 tasks on 30 real sites, graded by the CU harness's own grade_observation. Rows below measured on the runs that completed.",
  cols: ["arm", "model", "pass", "median s", "p90 s", "$/task", "calls", "false accepts"],
  rows: [
    {
      arm: "script arm, verified",
      model: "claude-opus",
      pass: "37/40 (92%)",
      median: "12.0",
      p90: "28.8",
      cost: "0.099",
      calls: "2.12",
      fa: "0",
      ours: true,
      note: "not like-for-like: stronger model, CLI startup adds ~1–2 s/call",
    },
    {
      arm: "script arm, first writes",
      model: "gpt-6.1-sol",
      pass: "36/40",
      median: "19.1",
      p90: "—",
      cost: "0.012",
      calls: "2.52",
      fa: "0",
      ours: true,
    },
    {
      arm: "exact replay (phase D)",
      model: "gpt-6.1-sol",
      pass: "36/40",
      median: "3.0",
      p90: "—",
      cost: "0.003",
      calls: "0.25",
      fa: "0",
      ours: true,
      note: "33 of 40 served at 0 calls; fixed rerun: 35/36 at 1.4 s median",
    },
    {
      arm: "baseline one-shot",
      model: "gpt-6.1-sol",
      pass: "62/68 (91%)",
      median: "12.5",
      p90: "38.0",
      cost: "0.0077",
      calls: "1.35",
      fa: "4",
      ours: false,
    },
    {
      arm: "baseline one-shot",
      model: "gpt-6-luna",
      pass: "50/70 (71%)",
      median: "16.1",
      p90: "39.9",
      cost: "0.0006",
      calls: "1.23",
      fa: "20",
      ours: false,
    },
    {
      arm: "map arm (DSL, no script)",
      model: "gpt-6.1-sol",
      pass: "15/17 (88%)",
      median: "5.4",
      p90: "9.8",
      cost: "0.0096",
      calls: "1.35",
      fa: "2",
      ours: true,
      note: "nav tasks only — the org spend limit stopped the rest",
    },
    {
      arm: "map arm (DSL, no script)",
      model: "gpt-6-luna",
      pass: "13/18 (72%)",
      median: "4.8",
      p90: "15.4",
      cost: "0.0005",
      calls: "1.17",
      fa: "5",
      ours: true,
      note: "nav tasks only",
    },
  ],
  footnotes: [
    "Historical dev3, same set and grader (earlier dates, gpt-6-luna): script_first grounded repair 77% at 6.0 s median; browser_use default 96% at 15.6 s.",
    "21 of 160 baseline rows never ran (OpenAI org spend limit, not task failures) and are excluded, not counted as fails.",
    "The honest read: the map is faster on every site measured. The DSL arm is not yet as accurate; the verified-script arm is the accuracy path.",
  ],
};

export const PHASES = {
  caption:
    "The reuse ladder — dev3, gpt-6.1-sol, fixed rerun. Asking again is near-free: same shape, reworded, or new slot values reuse verified scripts.",
  cols: ["phase", "pass", "median s", "p90 s", "calls/task", "$/task", "paths taken"],
  rows: [
    ["A · first write", "36/36", "14.9", "24.1", "2.27", "0.0179", "all writes"],
    ["B · reworded", "36/36", "4.2", "13.9", "1.87", "0.0089", "30 shape · 8 write"],
    ["C · new value", "30/31", "8.1", "22.0", "2.12", "0.0152", "12 shape · 21 write"],
    ["D · exact repeat", "35/36", "1.4", "7.1", "0.25", "0.0012", "32 exact · 2 shape"],
  ],
  note: "0 false accepts in every phase. Pass counts exclude site-down rows (external).",
};

export const REPLAY = {
  cols: ["runtime", "pass", "median s", "mean s", "p90 s"],
  rows: [
    ["cold, media loaded", "70/70", "2.20", "4.07", "6.72"],
    ["cold, media blocked", "70/70", "2.09", "2.91", "5.30"],
    ["warm worker", "70/70", "0.94", "1.68", "3.61"],
    ["warm + HTTP replay", "70/70", "0.73", "1.61", "3.58"],
  ],
  note: "0 model calls on every row; 74/74 paired rows gave the same answer and grade as the old runtime. HTTP replay is compiled only for read-only scripts whose answer sits verbatim on the GET page.",
};

export const PARALLEL = {
  caption: "Batch runner, 4 workers, cap 2 per site — reuse-aware waves: one leader writes, followers reuse.",
  rows: [
    { what: "exact replays, 188 rows", seq: "337.6 s wall", fast: "112.3 s wall", same: "same answers + grades, 212/212" },
    { what: "paid B/C tasks, 16 rows", seq: "91.9 s wall", fast: "31.2 s wall", same: "16/16 both, 0 false accepts" },
    { what: "full bench A–D, 151 rows", seq: "2630 s · 132 pass", fast: "795 s · 131 pass", same: "3.3× wall, equal accuracy, 0 false accepts" },
    { what: "empty library, 10 tasks", seq: "10 writes naive", fast: "5 writes + 5 reuses", same: "30% fewer calls, 34% less wall" },
  ],
};

export const MAPPING = {
  cols: ["site", "templates", "cost $", "crawl wall s"],
  rows: [
    ["blazedemo.com", "3", "0.013", "29.9"],
    ["dev.mysql.com", "1", "0.026", "189.0"],
    ["shakespeare.mit.edu", "7", "0.034", "250.9"],
    ["docs.godotengine.org", "2", "0.037", "215.9"],
    ["www.fileformat.info", "4", "0.041", "168.7"],
    ["demoqa.com", "17", "0.111", "199.2"],
    ["commonmark.org", "17", "0.160", "428.5"],
    ["www.erlang.org", "20", "0.230", "247.4"],
    ["metacpan.org", "25", "0.290", "207.1"],
    ["archlinux.org", "40", "0.416", "255.0"],
    ["learn.microsoft.com", "30", "0.537", "430.4"],
    ["specifications.freedesktop.org", "52", "0.717", "301.9"],
    ["linux.die.net / adaic.org", "0", "0.000", "3–6"],
  ],
  total: "30 dev3 sites: $5.41 one-time, 112.5 min of crawling.",
  note: "Two sites (adaic.org, linux.die.net) answered with bot challenges: no map, no task, $0. Zero-model code-labelled maps: $0 for 8 sites vs $1.74 model-labelled, 15/15 vs 14/15 downstream — SPECULATIVE (one rep, n=15).",
};

export const BOOKS_WIKI = {
  cols: ["site", "arm", "luna", "6.1-sol", "6.2-sol", "median s (luna/6.1/6.2)"],
  rows: [
    ["books", "baseline", "96%", "100%", "100%", "11.8 / 8.6 / 8.3"],
    ["books", "map (pre-mapped)", "83%", "83%", "83%", "6.1 / 5.3 / 6.2"],
    ["wiki, graded", "baseline", "100%", "92%", "100%", "9.1 / 12.8 / 7.1"],
    ["wiki, graded", "map (pre-mapped)", "58%", "75%", "83%", "5.2 / 4.8 / 4.2"],
  ],
  note: "Every map-arm miss was an expressiveness gap the planner named (sum, count_where, find_text), not wrong navigation — and it said so instead of guessing. Those fixes were written after seeing these tasks, so books and wiki are now dev sets.",
};

export const HEAL_DEMO = {
  title: "A redesign was simulated on books.toscrape.com.",
  steps: [
    { k: "before", body: "Check on the real site: catalogue fresh; book_detail drift (an optional strip missing on the fresh instance — cosmetic, kept)." },
    { k: "inject", body: "Playwright route() rewrites the HTML mid-flight: product_main → product-summary, table-striped → table-info." },
    { k: "verdict", body: "book_detail broken — price, availability, rating, info table all missing. catalogue stays fresh." },
    { k: "heal", body: "Re-mapped only book_detail: $0.011, ~20 s, saved as v4 with a per-template diff." },
    { k: "proof", body: "The old v3 script under the redesign fails loudly: SELECTOR_MISSING — no wrong answer. The v4 map answers in 1 call." },
    { k: "rollback", body: "rollback 3 → v3 active again, v4 marked rolled_back. The real site was never redesigned." },
  ],
};

export const BASELINE_STILL_WINS = [
  {
    title: "The DSL map arm is behind on easy tasks.",
    body: "Without a model-written script, the map arm scored 72–88% on dev3 nav vs the baseline's 83–100%, and 58–83% on books/wiki vs 92–100%. It is faster on every site measured — median 4.8–5.4 s vs 8.4–13.6 s — but \u201cas accurate\u201d is not yet true. These sites are easy for a one-shot script writer: static HTML, the start page holds most of what's needed.",
  },
  {
    title: "Two of thirty dev3 sites can't be mapped at all.",
    body: "adaic.org and linux.die.net answer crawlers with bot challenges. No map, no script, no task — $0 spent on them. What to send when a site asks bots to identify themselves is an open founders' call.",
  },
  {
    title: "Every failure on 21 Nov was an abstention. Good — and still a failure.",
    body: "51 of 382 rows failed with no answer and 0 false accepts. fileformat.info served Cloudflare 521 all day (site down, not drift — repairs burned $0.72 retrying). MIT Hamlet navigated correctly, then Atlas's own grounding check refused a <title> answer — a false reject worth about +2 tasks per arm. Guru99's writer prompt contradicts its own credential guard.",
  },
  {
    title: "These are dev sets now.",
    body: "Expressiveness fixes were written after seeing books, wiki and dev3 tasks. An accuracy claim needs a fresh pre-registered set; heldout3 stays frozen.",
  },
];

export const FAILURES = {
  cols: ["task", "rows failed", "what happened"],
  rows: [
    ["fileformat heart + snowman", "20", "Cloudflare 521 — the site was down. Scripts abstained correctly; the repair loop kept paying for retries."],
    ["MIT Hamlet / Macbeth", "8", "Correct navigation refused by Atlas's own grounding check: document.title is not visible page text. A false reject."],
    ["Guru99 register", "8", "The writer prompt forbids all credentials; the code guard allows task-given ones. Prompt/code mismatch."],
    ["Godot signals", "3", "Flaky JS search page — empty queries, hidden links."],
    ["adaic + linux.die.net", "12", "No map: bot challenges at crawl time. By policy, not worked around."],
  ],
  note: "Source: failures_20261121.md — 51 of 382 rows, $1.32 (34%) and 2715 s (49%) spent producing no answer.",
};

export const TIMELINE = [
  {
    when: "19 Nov · overnight",
    what: "The pipeline built end to end: crawl → cluster → label → verify → versioned store. First eval: the map is 30–60% faster, the baseline is more accurate. Selector relaxation took an infobox pick from 12% to 100% held-out coverage.",
  },
  {
    when: "19 Nov · day",
    what: "The review said deterministic codegen covers ~28% of dev3 — so a model writes the script once, grounded in the map, checked in code and by a verifier, repaired ≤3×. Opus: 37/40, 0 false accepts. Spider merged (AGPL, one import). One map per login state.",
  },
  {
    when: "20 Nov",
    what: "Reuse by task shape: scripts filed by (site, template, shape, slots). Exact repeat = 0 calls, ~3 s. A wrong-answer scare produced the safe-replay rules: same template, same answer form, stored correction re-applied. Sol runs 1–2: 36/40 first writes, 0 false accepts.",
  },
  {
    when: "21 Nov",
    what: "Worker pool, media blocking, HTTP replay, reuse-aware batch runner. Replays 336 s → 112 s; full bench 3.3× faster at equal accuracy. Failures taxonomy written: 51 rows, every one an abstention.",
  },
  {
    when: "status",
    what: "Prototype, local only. Login-state maps, stale checks, partial re-map and rollback all demonstrated. Open: bot-identification policy, AGPL from the Spider merge, geo-varied sites, and whether maps can be shared between customers.",
  },
];

export const FOOTER = {
  date: "21 November 2026",
  note: "Prototype, local only. Numbers above are from atlas/LOG.md and atlas/eval/results/. Anything tagged speculative is marked where it stands.",
};
