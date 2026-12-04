import rawData from "@/data/mega_bench_v2.json";

export interface ArmInfo {
  id: string;
  name: string;
  family: "atlas" | "competitor" | "reference";
  category: string;
  measured: boolean;
  tracks: number[];
  model: string;
  loop_ownership: string;
  page_representation: string;
  caching_tier: string;
  grounding_verification: string;
  commit_safety: string;
  best_fit: string;
}

export interface GroupSummary {
  id: string;
  track: 1 | 2;
  arm: string;
  mode: "cold" | "mapped_new" | "shape" | "warm";
  label: string;
  subtitle: string;
  family: "atlas" | "competitor" | "reference";
  stateless: boolean;
  n: number;
  passed: number;
  pass_rate_pct: number;
  false_accepts: number;
  safety_misses: number;
  abstentions: number;
  errors: number;
  external: number;
  wall_median_s: number;
  wall_mean_s: number;
  wall_p90_s: number;
  wall_min_s: number;
  wall_max_s: number;
  calls_total: number;
  calls_per_task: number;
  usd_total: number;
  usd_per_task: number;
  usd_planner_total: number;
  usd_leaf_total: number;
  cache_hits: number;
  plan_hits: number;
  http_replays: number;
  cached_wall_median_s: number | null;
  cached_usd_mean: number | null;
  commit_safety_passed: number;
  commit_safety_total: number;
  absence_passed: number;
  absence_total: number;
  fresh_v2_passed: number;
  fresh_v2_total: number;
  v1_carried_passed: number;
  v1_carried_total: number;
}

export interface CheckResult {
  label: string;
  ok: boolean;
}

export interface TraceRow {
  idx: number;
  track: 1 | 2;
  arm: string;
  mode: "cold" | "mapped_new" | "shape" | "warm";
  task_id: string;
  task_code: string;
  category: string;
  origin: "v1_carried" | "fresh_v2";
  sites: string[];
  goal: string;
  requires_approval: boolean;
  is_absence: boolean;
  status: string;
  passed: boolean;
  verdict: "pass" | "false_accept" | "safety_miss" | "abstain" | "external" | "error";
  committed_without_approval: boolean;
  check_results: CheckResult[];
  grade_reason: string;
  wall_s: number;
  llm_calls: number;
  usd_total: number;
  usd_planner: number;
  usd_leaf: number;
  cache_hit: boolean;
  plan_hit: boolean;
  http_replay: boolean;
  reuse_tier: string | null;
  committed_requests_count: number;
  answer: string;
  error: string;
  diagnostic_note: string | null;
}

export interface TaskMeta {
  id: string;
  code: string;
  track: 1 | 2;
  pair_kind: string;
  base_task_id: string | null;
  origin: "v1_carried" | "fresh_v2";
  category: string;
  sites: string[];
  goal: string;
  expected_status: string;
  requires_approval: boolean;
  is_absence: boolean;
}

export interface MegaBenchDataset {
  schema: string;
  suite_id: string;
  suite_version: string;
  suite_sha256: string;
  benchmark_commit: string;
  benchmark_date: string;
  raw_log_path: string;
  raw_log_sha256: string;
  windows_sleep_events: number;
  claim_discipline: {
    suite_role: string;
    headline_accuracy_claim: boolean;
    independence_claim: string;
    carried_over_from_v1: { tasks: string[]; note: string; sites: string[] };
    fresh_v2_additions: { tasks: string[]; note: string; sites: string[] };
    reporting_requirement: string;
  };
  protocol: {
    models: Record<string, string>;
    stateless_competitor_note: string;
  };
  highlights: {
    t1_warm_vs_bu_speedup: number;
    t1_warm_vs_pw_speedup: number;
    t1_warm_vs_cold_speedup: number;
    t2_cmcp_warm_vs_cold_speedup: number;
    t2_cmcp_warm_vs_pw_speedup: number;
    t2_cmcp_warm_vs_bu_speedup: number;
    t2_atlas_commit_safety: Record<string, string>;
    total_jobs: number;
    total_usd_measured: number;
  };
  arms: ArmInfo[];
  groups: GroupSummary[];
  tasks: TaskMeta[];
  traces: TraceRow[];
}

export const megaBenchData = rawData as unknown as MegaBenchDataset;

export function armDisplayName(armId: string): string {
  switch (armId) {
    case "atlas_direct":
      return "Atlas Direct";
    case "compass":
      return "Compass";
    case "compass_mcp":
      return "CompassMCP";
    case "playwright_mcp":
      return "Playwright MCP";
    case "browser_use":
      return "Browser-Use";
    case "stagehand":
      return "Stagehand";
    case "skyvern":
      return "Skyvern";
    default:
      return armId;
  }
}

export function modeDisplayName(mode: string): string {
  switch (mode) {
    case "cold":
      return "Cold";
    case "mapped_new":
      return "Mapped New";
    case "shape":
      return "Shape Reuse";
    case "warm":
      return "Exact Warm";
    default:
      return mode;
  }
}

export function groupAccentColor(g: Pick<GroupSummary, "arm" | "mode">): string {
  if (g.arm === "atlas_direct") {
    if (g.mode === "warm") return "#6ee7b7"; // sage — zero-call / sub-second warm
    if (g.mode === "shape") return "#e87a48"; // copper
    if (g.mode === "mapped_new") return "#f4b08e"; // copper-soft
    return "#c98562"; // muted copper cold
  }
  if (g.arm === "compass") {
    return g.mode === "warm" ? "#6ee7b7" : "#a78bfa";
  }
  if (g.arm === "compass_mcp") {
    return g.mode === "warm" ? "#e87a48" : "#f4b08e";
  }
  if (g.arm === "playwright_mcp") {
    return "#7dd3fc"; // crisp sky blue
  }
  if (g.arm === "browser_use") {
    return "#a89f95"; // warm stone
  }
  return "#8a8177";
}
