/**
 * Every number on the site. Per-task rows come from data/rows.json (built by data/build_rows.py
 * from atlas/eval/results/*.jsonl); the summary tables below are copied from the named result files.
 * Scope: the Atlas approach on gpt-6.1-sol. The new-sites panel is a claude-opus run and says so.
 */
import rowsJson from "./rows.json";

export const REPO = "https://github.com/advcode118/atlas-computer-use";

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

/** [site, templates, cost_usd, mapping_wall_s, bot_challenged] */
export type MappingRow = [string, number, number, number, boolean];

export const ROWS = rowsJson as unknown as {
  source: Record<string, string>;
  sol: Row[];
  n15: Row[];
  bu: Row[];
  failures: Failure[];
  baselines: Baseline[];
  mapping: MappingRow[];
  mappingTotals: { sites: number; usd: number; minutes: number };
};

export const PHASE_LABEL: Record<string, string> = {
  A: "A · first write",
  B: "B · reworded",
  C: "C · new value",
  D: "D · exact repeat",
};

/** dev3_shape_gpt-6.1-sol_full_fixed.md — pass excludes external rows; sites were pre-mapped. */
export const LADDER = [
  { phase: "A · first write", pass: "36/36", median: 14.9, p90: 24.1, calls: 2.27, usd: 0.0179, reused: "0 of 40" },
  { phase: "B · reworded", pass: "36/36", median: 4.2, p90: 13.9, calls: 1.87, usd: 0.0089, reused: "30 of 38" },
  { phase: "C · new value", pass: "30/31", median: 8.1, p90: 22.0, calls: 2.12, usd: 0.0152, reused: "12 of 33" },
  { phase: "D · exact repeat", pass: "35/36", median: 1.4, p90: 7.1, calls: 0.25, usd: 0.0012, reused: "34 of 40" },
];

/** replay_bench.md: 70 zero-call rows per runtime; 4 of 74 candidates needed a model and were excluded. */
export const REPLAY = [
  { runtime: "cold, media loaded", median: 2.2, mean: 4.07, p90: 6.72 },
  { runtime: "cold, media blocked", median: 2.09, mean: 2.91, p90: 5.3 },
  { runtime: "warm worker", median: 0.94, mean: 1.68, p90: 3.61 },
  { runtime: "warm + HTTP replay", median: 0.73, mean: 1.61, p90: 3.58 },
];

/** parallel_bench.md + parallel_bench_replay.jsonl + full_bench_20261121.md */
export const PARALLEL = [
  { what: "replay workload · 212 rows", detail: "106 tasks × 2 rounds · 188 zero-call · 24 fallback/timeout", seq: 671.8, batch: 224.1 },
  { what: "paid B/C tasks · 16 rows", detail: "16/16 passed in both arms", seq: 91.9, batch: 31.2 },
  { what: "full bench A–D · 151 rows", detail: "131/151 vs 132/151 · 3 grades differed", seq: 2630, batch: 795 },
];

/** Latest row per site in dev3_maps.jsonl, generated into rows.json by data/build_rows.py. */
export const MAPPING = ROWS.mapping;

/** new15_20261122.md (claude-opus). */
export const NEW15 = {
  mappingMean: 197,
  scriptMean: 28,
  variantMedian: 11,
  repeatMedian: 4,
};
