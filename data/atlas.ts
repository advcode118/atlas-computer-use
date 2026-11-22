/**
 * Every number on the site. Per-task rows come from data/rows.json (built by data/build_rows.py
 * from atlas/eval/results/*.jsonl); the summary tables below are copied from the named result files.
 * Scope: the Atlas approach on gpt-6.1-sol. The new-sites panel is a claude-opus run and says so.
 */
import rowsJson from "./rows.json";

export const REPO = "https://github.com/advcode118/alexs-computeruseoptimisation";

/** [phase, site, latency_s, correct, external, false_accept, path, usd, llm_calls, automap_s] */
export type Row = [string, string, number, number, number, number, string, number, number, number];
export type Failure = {
  run: "sol" | "n15";
  phase: string;
  site: string;
  external: boolean;
  false_accept: boolean;
  reason: string;
};

export type Baseline = {
  arm: string;
  label: string;
  pass: number;
  total: number;
  median: number;
  mean: number;
  p90: number;
  usd: number;
  wrong: number;
  note: string;
};

export const ROWS = rowsJson as unknown as {
  source: Record<string, string>;
  sol: Row[];
  n15: Row[];
  bu: Row[];
  failures: Failure[];
  baselines: Baseline[];
};

export const PHASE_LABEL: Record<string, string> = {
  A: "A · first write",
  B: "B · reworded",
  C: "C · new value",
  D: "D · exact repeat",
};

/** dev3_shape_gpt-6.1-sol_full_fixed.md — pass excludes external rows. */
export const LADDER = [
  { phase: "A · first write", pass: "36/36", median: 14.9, p90: 24.1, calls: 2.27, usd: 0.0179, reused: "0 of 40" },
  { phase: "B · reworded", pass: "36/36", median: 4.2, p90: 13.9, calls: 1.87, usd: 0.0089, reused: "30 of 38" },
  { phase: "C · new value", pass: "30/31", median: 8.1, p90: 22.0, calls: 2.12, usd: 0.0152, reused: "12 of 33" },
  { phase: "D · exact repeat", pass: "35/36", median: 1.4, p90: 7.1, calls: 0.25, usd: 0.0012, reused: "34 of 40" },
];

/** replay bench (atlas/LOG.md, 21 Nov): 70 exact replays, 0 model calls. */
export const REPLAY = [
  { runtime: "cold, media loaded", median: 2.2, mean: 4.07, p90: 6.72 },
  { runtime: "cold, media blocked", median: 2.09, mean: 2.91, p90: 5.3 },
  { runtime: "warm worker", median: 0.94, mean: 1.68, p90: 3.61 },
  { runtime: "warm + HTTP replay", median: 0.73, mean: 1.61, p90: 3.58 },
];

/** speed_round_20261121.md + full_bench_20261121.md */
export const PARALLEL = [
  { what: "exact replays · 188 rows", seq: 337.6, batch: 112.3 },
  { what: "paid B/C tasks · 16 rows", seq: 91.9, batch: 31.2 },
  { what: "full bench A–D · 151 rows", seq: 2630, batch: 795 },
];

/** Mapping log, dev3 (30 sites, $5.41 total, 112.5 min crawling). */
export const MAPPING: [string, number, number, number][] = [
  ["blazedemo.com", 3, 0.013, 29.9],
  ["dev.mysql.com", 1, 0.026, 189.0],
  ["shakespeare.mit.edu", 7, 0.034, 250.9],
  ["docs.godotengine.org", 2, 0.037, 215.9],
  ["fileformat.info", 4, 0.041, 168.7],
  ["demoqa.com", 17, 0.111, 199.2],
  ["commonmark.org", 17, 0.16, 428.5],
  ["erlang.org", 20, 0.23, 247.4],
  ["metacpan.org", 25, 0.29, 207.1],
  ["archlinux.org", 40, 0.416, 255.0],
  ["learn.microsoft.com", 30, 0.537, 430.4],
  ["specifications.freedesktop.org", 52, 0.717, 301.9],
];

/** new15_20261122.md (claude-opus). */
export const NEW15 = {
  mappingMean: 197,
  scriptMean: 28,
  firstVisitMean: 226,
  variantMedian: 11,
  repeatMedian: 4,
};
