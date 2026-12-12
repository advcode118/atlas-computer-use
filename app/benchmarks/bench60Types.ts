import rawBench60 from "../../data/bench60.json";

export interface ArmSummary {
  n: number;
  passed: number;
  fa: number;
  pass_pct: number;
  med_s: number;
  mean_s: number;
  p90_s: number;
  usd_total: number;
  usd_per_task: number;
  zero_cost_hits: number;
}

export interface TaskArmResult {
  passed: boolean;
  fa: boolean;
  wall_s: number;
  usd: number;
  calls: number;
  http: boolean;
  cache: boolean;
}

export interface Bench60Task {
  id: string;
  track: number;
  site: string;
  prompt: string;
  expected: string;
  results: Record<string, TaskArmResult>;
}

export interface Bench60Category {
  id: string;
  label: string;
  description: string;
  complexity: string;
  order: number;
  tracks: number[];
  product: string;
  task_count: number;
  arms: Record<string, ArmSummary>;
  tasks: Bench60Task[];
}

export interface Bench60Dataset {
  suite_id: string;
  version: string;
  total_tasks: number;
  total_jobs: number;
  total_spend_usd: number;
  models: Record<string, string>;
  scopes: Record<"all" | "atlas_t1" | "compass_t2", Record<string, ArmSummary>>;
  compass_cached_plan_warm: ArmSummary;
  categories: Bench60Category[];
}

export const bench60Data = rawBench60 as unknown as Bench60Dataset;
