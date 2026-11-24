import rawStats from "@/data/stats.json";
import {
  cleanDateLabel,
  cleanModelLabel,
  formatMultiplier,
  formatShortDate,
  sanitizeSourcePath,
} from "./format";

// Strict runtime guards: missing or invalid keys fail the build immediately.
function isRecord(v: unknown): v is Record<string, unknown> {
  return typeof v === "object" && v !== null && !Array.isArray(v);
}

function reqObj(obj: Record<string, unknown>, key: string, path: string): Record<string, unknown> {
  const v = obj[key];
  if (!isRecord(v)) throw new Error(`stats.json missing object at ${path}.${key}`);
  return v;
}

function reqArr(obj: Record<string, unknown>, key: string, path: string): unknown[] {
  const v = obj[key];
  if (!Array.isArray(v)) throw new Error(`stats.json missing array at ${path}.${key}`);
  return v;
}

function reqStr(obj: Record<string, unknown>, key: string, path: string): string {
  const v = obj[key];
  if (typeof v !== "string" || v.length === 0) {
    throw new Error(`stats.json missing non-empty string at ${path}.${key}`);
  }
  return v;
}

function optStr(obj: Record<string, unknown>, key: string, path: string): string | undefined {
  const v = obj[key];
  if (v === undefined || v === null) return undefined;
  if (typeof v !== "string") throw new Error(`stats.json invalid string at ${path}.${key}`);
  return v;
}

function reqNum(obj: Record<string, unknown>, key: string, path: string): number {
  const v = obj[key];
  if (typeof v !== "number" || !Number.isFinite(v)) {
    throw new Error(`stats.json missing finite number at ${path}.${key}`);
  }
  return v;
}

function reqNullableNum(obj: Record<string, unknown>, key: string, path: string): number | null {
  const v = obj[key];
  if (v === null) return null;
  if (typeof v !== "number" || !Number.isFinite(v)) {
    throw new Error(`stats.json expected finite number or null at ${path}.${key}`);
  }
  return v;
}

function reqBool(obj: Record<string, unknown>, key: string, path: string): boolean {
  const v = obj[key];
  if (typeof v !== "boolean") {
    throw new Error(`stats.json missing boolean at ${path}.${key}`);
  }
  return v;
}

function optNum(obj: Record<string, unknown>, key: string, path: string): number | undefined {
  const v = obj[key];
  if (v === undefined || v === null) return undefined;
  if (typeof v !== "number" || !Number.isFinite(v)) {
    throw new Error(`stats.json invalid number at ${path}.${key}`);
  }
  return v;
}

function optCi(
  obj: Record<string, unknown>,
  key: string,
  path: string
): readonly [number, number] | undefined {
  const v = obj[key];
  if (v === undefined || v === null) return undefined;
  if (!Array.isArray(v) || v.length !== 2 || typeof v[0] !== "number" || typeof v[1] !== "number") {
    throw new Error(`stats.json invalid ci95 tuple at ${path}.${key}`);
  }
  return [v[0], v[1]] as const;
}

function reqStrArr(obj: Record<string, unknown>, key: string, path: string): string[] {
  return reqArr(obj, key, path).map((item, idx) => {
    if (typeof item !== "string") {
      throw new Error(`stats.json expected string at ${path}.${key}[${idx}]`);
    }
    return item;
  });
}

function optStrArr(obj: Record<string, unknown>, key: string, path: string): string[] | undefined {
  if (obj[key] === undefined || obj[key] === null) return undefined;
  return reqStrArr(obj, key, path);
}

function reqMatch(text: string, re: RegExp, label: string): RegExpMatchArray {
  const m = text.match(re);
  if (!m) {
    throw new Error(`stats.json failed to extract ${label} from "${text}"`);
  }
  return m;
}

function reqIntMatch(text: string, re: RegExp, label: string): number {
  const m = reqMatch(text, re, label);
  const raw = m[1]?.replace(/,/g, "");
  const n = Number(raw);
  if (!raw || !Number.isFinite(n)) {
    throw new Error(`stats.json extracted non-numeric ${label} from "${text}"`);
  }
  return n;
}

// Exported data types
export interface HeadToHeadArm {
  id: "browser_use" | "atlas_first" | "atlas_reworded" | "atlas_new_value" | "atlas_repeat";
  arm: string;
  plainLabel: string;
  shortLabel: string;
  phaseTag?: "A" | "B" | "C" | "D";
  phaseNote: string;
  encoding: "baseline" | "first" | "adapt" | "repeat";
  pass: number;
  n: number;
  pct?: number;
  ci95?: readonly [number, number];
  wrong: number;
  wrongNote?: string;
  abstainOrFail?: number;
  medianS: number;
  meanS?: number;
  p90S?: number;
  usdPerTask: number;
  callsPerTask?: number;
  reusedShape?: string;
  zeroCallRows?: number;
  zeroCallPasses?: number;
  misses?: string[];
}

export interface Denom38Arm {
  label: string;
  pass: number;
  n: number;
  wrong: number;
  medianS: number;
  usdPerTask: number;
}

export interface HeldoutRound {
  id: "r0" | "r8" | "r10";
  codeTag: string;
  plainLabel: string;
  badge: string;
  isHeldout: boolean;
  title: string;
  correct: number;
  n: number;
  abstain: number;
  wrong: number;
  pct?: number;
  ci95?: readonly [number, number];
  firstContactMedianS: number;
  firstContactMaxS: number;
  usdRound: number;
  graderPass8k?: number;
  graderPass200k?: number;
  abstainCause?: string;
  exactRepeat?: {
    n: number;
    pass: number;
    labelExactNote: string;
    medianS: number;
    meanS: number;
    maxS: number;
    modelCalls: number;
  };
}

export interface Heldout6MissSite {
  site: string;
  misses: number;
}

export interface Heldout6Data {
  status: string;
  round: string;
  tuned: boolean;
  date: string;
  shortDate: string;
  model: string;
  code: string;
  set: string;
  protocol: string;
  grader: string;
  n: number;
  graderPass: number;
  pct: number;
  abstain: number;
  wrong: number;
  labelExact: number;
  pageCheckFail: number;
  falseAccept: number;
  external: number;
  sites: number;
  sitesAllVariantsPassed: number;
  missSites: Heldout6MissSite[];
  phaseAFirstVisitMedianS: number;
  automapMedianS: number;
  crawlBudgetS: number;
  phaseBMedianS: number;
  phaseCMedianS: number;
  allRowsMedianS: number;
  warmN: number;
  warmPass: number;
  warmMedianS: number;
  warmZeroCallCount: number;
  warmZeroCallMedianS: number;
  modelCallsR0: number;
  usdNotionalR0: number;
  modelCallsTotal: number;
  usdNotionalTotal: number;
  tasksOver4Calls: number;
  headline: string;
  caveats: string[];
}

export interface GrokBotArmMeta {
  label: string;
  short: string;
}

export interface GrokBotBaselineRun {
  wallS: number;
  modelCalls: number | null;
  usd: number | null;
  status: string;
}

export interface GrokBotAtlasRun {
  wallS: number;
  modelCalls: number;
  usd: number;
  status: string;
  how: string;
  automapS: number | null;
}

export interface GrokBotWarmRepeatPair {
  baseline: GrokBotBaselineRun;
  atlas: GrokBotAtlasRun;
  speedup: number;
}

export interface GrokBotFirstVisitPair {
  baseline: GrokBotBaselineRun;
  atlas: GrokBotAtlasRun;
  atlasSlowerBy: number;
}

export interface GrokBotRow {
  id: string;
  site: string;
  task: string;
  answer: string;
  warmRepeat: GrokBotWarmRepeatPair;
  firstVisit: GrokBotFirstVisitPair;
}

export interface GrokBotFollowUp {
  site: string;
  task: string;
  answer: string;
  baseline: GrokBotBaselineRun;
  atlas: GrokBotAtlasRun;
  speedup: number;
}

export interface GrokBotPhaseArmTotal {
  totalWallS: number;
  medianWallS: number;
  verified: number;
  wrong: number;
  totalUsd: number | null;
  modelCalls: number | null;
}

export interface GrokBotPhaseTotal {
  baseline: GrokBotPhaseArmTotal;
  atlas: GrokBotPhaseArmTotal;
}

export interface GrokBotAllRunsArm {
  totalWallS: number;
  totalUsd: number | null;
  modelCalls: number | null;
  runs: number;
}

export interface GrokBotComparisonData {
  date: string;
  arms: {
    baseline: GrokBotArmMeta;
    atlas: GrokBotArmMeta;
  };
  armSetup: {
    baseline: string;
    atlas: string;
  };
  sites: number;
  phases: {
    warmRepeat: string;
    firstVisit: string;
    followUp: string;
  };
  rows: GrokBotRow[];
  followUp: GrokBotFollowUp;
  totals: {
    warmRepeat: GrokBotPhaseTotal;
    firstVisit: GrokBotPhaseTotal;
    allRuns: {
      baseline: GrokBotAllRunsArm;
      atlas: GrokBotAllRunsArm;
    };
  };
  ratios: {
    warmSpeedupTotal: number;
    warmSpeedupMedian: number;
    firstVisitAtlasSlowerTotal: number;
    firstVisitAtlasSlowerMedian: number;
    followUpSpeedup: number;
  };
  pricingNote: string;
  windows: {
    atlas: string;
    baseline: string;
  };
  code: string;
  caveats: string[];
}

export interface AtlasStats {
  schema: string;
  auditedAt: string;
  hero: {
    firstVisit: HeadToHeadArm;
    browserUse: HeadToHeadArm;
    repeat: HeadToHeadArm;
    firstWriteMedianS: number;
    repeatMedianS: number;
    firstWriteVsRepeatRatio: string;
    repeatVsBuSpeedup: string;
    repeatVsBuCostRatio: string;
    dev3N: number;
    dev3Sites: number;
    dev3Model: string;
    r0Wrong: number;
    r0Correct: number;
    r0N: number;
    r0Abstain: number;
    r0Model: string;
    h6Wrong: number;
    h6FirstVisitS: number;
    h6Correct: number;
    h6N: number;
    h6Abstain: number;
    h6PageCheckFail: number;
    h6Model: string;
    heldoutWrongTotal: number;
    heldoutTotalRuns: number;
    heldoutTotalSites: number;
  };
  headToHead: {
    title: string;
    date: string;
    model: string;
    taskSet: string;
    dev3Sites: number;
    grader: string;
    arms: HeadToHeadArm[];
    denom38Note: string;
    denom38Arms: Denom38Arm[];
    repeatVsFirstWriteRatio: string;
    repeatVsBrowserUseSpeedup: string;
    repeatVsBrowserUseCostRatio: string;
  };
  heldout5: {
    date: string;
    shortDate: string;
    model: string;
    taskSet: string;
    siteCount: number;
    graderOldChars: string;
    graderNewChars: string;
    graderPr: string;
    rounds: [HeldoutRound, HeldoutRound, HeldoutRound];
    new15: {
      title: string;
      date: string;
      model: string;
      total: string;
      falseAccepts: number;
      caveat: string;
    };
  };
  heldout6: Heldout6Data;
  grokbotComparison: GrokBotComparisonData;
  lookFallback: {
    prTag: string;
    prNumber: string;
    model: string;
    taskSet: string;
    beforePass: number;
    v1Pass: number;
    afterPass: number;
    n: number;
    ci95: readonly [number, number];
    wrong: number;
    abstainAfter: number;
    compositeNote: string;
    extraCallsMean: number;
    extraSMean: number;
    safetyExample: string;
  };
  architecture: {
    built: string[];
    roadmapNotBuilt: string[];
    nightlyReplayBadge: string;
    nightlyReplayScripts: number;
  };
  draftPrList: string[];
  mergedPrList: string[];
  prAsOf: string;
  provenanceFiles: string[];
  relatedPrs: string[];
}

function parseGrokBotBaselineRun(
  raw: Record<string, unknown>,
  path: string
): GrokBotBaselineRun {
  return {
    wallS: reqNum(raw, "wall_s", path),
    modelCalls: reqNullableNum(raw, "model_calls", path),
    usd: reqNullableNum(raw, "usd", path),
    status: reqStr(raw, "status", path),
  };
}

function parseGrokBotAtlasRun(raw: Record<string, unknown>, path: string): GrokBotAtlasRun {
  return {
    wallS: reqNum(raw, "wall_s", path),
    modelCalls: reqNum(raw, "model_calls", path),
    usd: reqNum(raw, "usd", path),
    status: reqStr(raw, "status", path),
    how: reqStr(raw, "how", path),
    automapS: reqNullableNum(raw, "automap_s", path),
  };
}

function parseGrokBotPhaseArmTotal(
  raw: Record<string, unknown>,
  path: string
): GrokBotPhaseArmTotal {
  return {
    totalWallS: reqNum(raw, "total_wall_s", path),
    medianWallS: reqNum(raw, "median_wall_s", path),
    verified: reqNum(raw, "verified", path),
    wrong: reqNum(raw, "wrong", path),
    totalUsd: reqNullableNum(raw, "total_usd", path),
    modelCalls: reqNullableNum(raw, "model_calls", path),
  };
}

function parseGrokBotPhaseTotal(raw: Record<string, unknown>, path: string): GrokBotPhaseTotal {
  return {
    baseline: parseGrokBotPhaseArmTotal(reqObj(raw, "baseline", path), `${path}.baseline`),
    atlas: parseGrokBotPhaseArmTotal(reqObj(raw, "atlas", path), `${path}.atlas`),
  };
}

function parseGrokBotAllRunsArm(raw: Record<string, unknown>, path: string): GrokBotAllRunsArm {
  return {
    totalWallS: reqNum(raw, "total_wall_s", path),
    totalUsd: reqNullableNum(raw, "total_usd", path),
    modelCalls: reqNullableNum(raw, "model_calls", path),
    runs: reqNum(raw, "runs", path),
  };
}

function parseGrokBotComparison(root: Record<string, unknown>): GrokBotComparisonData {
  const path = "grokbot_comparison";
  const gb = reqObj(root, "grokbot_comparison", "root");
  const armsRaw = reqObj(gb, "arms", path);
  const parseArmMeta = (key: "baseline" | "atlas"): GrokBotArmMeta => {
    const p = `${path}.arms.${key}`;
    const obj = reqObj(armsRaw, key, `${path}.arms`);
    return {
      label: reqStr(obj, "label", p),
      short: reqStr(obj, "short", p),
    };
  };

  const armSetupRaw = reqObj(gb, "arm_setup", path);
  const phasesRaw = reqObj(gb, "phases", path);

  const rows: GrokBotRow[] = reqArr(gb, "rows", path).map((item, idx) => {
    const p = `${path}.rows[${idx}]`;
    if (!isRecord(item)) throw new Error(`stats.json invalid object at ${p}`);
    const warmRaw = reqObj(item, "warm_repeat", p);
    const warmPath = `${p}.warm_repeat`;
    const firstRaw = reqObj(item, "first_visit", p);
    const firstPath = `${p}.first_visit`;
    return {
      id: reqStr(item, "id", p),
      site: reqStr(item, "site", p),
      task: reqStr(item, "task", p),
      answer: reqStr(item, "answer", p),
      warmRepeat: {
        baseline: parseGrokBotBaselineRun(
          reqObj(warmRaw, "baseline", warmPath),
          `${warmPath}.baseline`
        ),
        atlas: parseGrokBotAtlasRun(reqObj(warmRaw, "atlas", warmPath), `${warmPath}.atlas`),
        speedup: reqNum(warmRaw, "speedup", warmPath),
      },
      firstVisit: {
        baseline: parseGrokBotBaselineRun(
          reqObj(firstRaw, "baseline", firstPath),
          `${firstPath}.baseline`
        ),
        atlas: parseGrokBotAtlasRun(reqObj(firstRaw, "atlas", firstPath), `${firstPath}.atlas`),
        atlasSlowerBy: reqNum(firstRaw, "atlas_slower_by", firstPath),
      },
    };
  });

  const followRaw = reqObj(gb, "follow_up", path);
  const followPath = `${path}.follow_up`;
  const followUp: GrokBotFollowUp = {
    site: reqStr(followRaw, "site", followPath),
    task: reqStr(followRaw, "task", followPath),
    answer: reqStr(followRaw, "answer", followPath),
    baseline: parseGrokBotBaselineRun(
      reqObj(followRaw, "baseline", followPath),
      `${followPath}.baseline`
    ),
    atlas: parseGrokBotAtlasRun(reqObj(followRaw, "atlas", followPath), `${followPath}.atlas`),
    speedup: reqNum(followRaw, "speedup", followPath),
  };

  const totalsRaw = reqObj(gb, "totals", path);
  const totalsPath = `${path}.totals`;
  const allRunsRaw = reqObj(totalsRaw, "all_runs", totalsPath);
  const allRunsPath = `${totalsPath}.all_runs`;

  const ratiosRaw = reqObj(gb, "ratios", path);
  const ratiosPath = `${path}.ratios`;
  const windowsRaw = reqObj(gb, "windows", path);
  const windowsPath = `${path}.windows`;

  return {
    date: reqStr(gb, "date", path),
    arms: {
      baseline: parseArmMeta("baseline"),
      atlas: parseArmMeta("atlas"),
    },
    armSetup: {
      baseline: reqStr(armSetupRaw, "baseline", `${path}.arm_setup`),
      atlas: reqStr(armSetupRaw, "atlas", `${path}.arm_setup`),
    },
    sites: reqNum(gb, "sites", path),
    phases: {
      warmRepeat: reqStr(phasesRaw, "warm_repeat", `${path}.phases`),
      firstVisit: reqStr(phasesRaw, "first_visit", `${path}.phases`),
      followUp: reqStr(phasesRaw, "follow_up", `${path}.phases`),
    },
    rows,
    followUp,
    totals: {
      warmRepeat: parseGrokBotPhaseTotal(
        reqObj(totalsRaw, "warm_repeat", totalsPath),
        `${totalsPath}.warm_repeat`
      ),
      firstVisit: parseGrokBotPhaseTotal(
        reqObj(totalsRaw, "first_visit", totalsPath),
        `${totalsPath}.first_visit`
      ),
      allRuns: {
        baseline: parseGrokBotAllRunsArm(
          reqObj(allRunsRaw, "baseline", allRunsPath),
          `${allRunsPath}.baseline`
        ),
        atlas: parseGrokBotAllRunsArm(
          reqObj(allRunsRaw, "atlas", allRunsPath),
          `${allRunsPath}.atlas`
        ),
      },
    },
    ratios: {
      warmSpeedupTotal: reqNum(ratiosRaw, "warm_speedup_total", ratiosPath),
      warmSpeedupMedian: reqNum(ratiosRaw, "warm_speedup_median", ratiosPath),
      firstVisitAtlasSlowerTotal: reqNum(ratiosRaw, "first_visit_atlas_slower_total", ratiosPath),
      firstVisitAtlasSlowerMedian: reqNum(ratiosRaw, "first_visit_atlas_slower_median", ratiosPath),
      followUpSpeedup: reqNum(ratiosRaw, "follow_up_speedup", ratiosPath),
    },
    pricingNote: reqStr(gb, "pricing_note", path),
    windows: {
      atlas: reqStr(windowsRaw, "atlas", windowsPath),
      baseline: reqStr(windowsRaw, "baseline", windowsPath),
    },
    code: reqStr(gb, "code", path),
    caveats: reqStrArr(gb, "caveats", path),
  };
}

function isFileToken(token: string): boolean {
  if (!token || /^https?:\/\//i.test(token) || /^PR\s*#/i.test(token)) return false;
  return /\.(?:jsonl|json|md|sh|py|ts|tsx|js|mjs|pdf)\b/i.test(token);
}

function extractProvenance(root: Record<string, unknown>): {
  files: string[];
  prs: string[];
} {
  const fileSet = new Set<string>();
  const prSet = new Set<string>();

  function processString(raw: string): void {
    const cleaned = sanitizeSourcePath(raw);
    // Capture any PR references for the separate Related PRs line
    for (const m of cleaned.matchAll(/PR\s*#\d+(?:\s*\([^)]+\)|\s+draft)?/gi)) {
      prSet.add(m[0].trim());
    }

    // Split semicolon-separated clauses first
    for (const clause of cleaned.split(";")) {
      const trimmed = clause.trim();
      if (!trimmed || /^PR\s*#/i.test(trimmed)) continue;

      // Capture optional commit note in parentheses from this clause
      const commitMatch = trimmed.match(/commits?\s+[0-9a-f]{7}(?:,\s*[0-9a-f]{7})*/i);
      const commitNote = commitMatch ? ` (${commitMatch[0]})` : "";

      // Extract real file tokens from the clause
      const fileMatches = trimmed.match(
        /(?:[A-Za-z0-9_.-]+\/)*[A-Za-z0-9_.-]+\.(?:jsonl|json|md|sh|py|ts|tsx|js|mjs)/g
      );
      if (!fileMatches) continue;

      for (const fileToken of fileMatches) {
        if (!isFileToken(fileToken)) continue;
        // Attach commit reference when a single file clause carries one
        const entry =
          fileMatches.length === 1 && commitNote ? `${fileToken}${commitNote}` : fileToken;
        fileSet.add(entry);
      }
    }
  }

  function walk(node: unknown): void {
    if (!isRecord(node)) return;
    for (const [k, v] of Object.entries(node)) {
      if (k === "source" && typeof v === "string") {
        processString(v);
      } else if (k === "sources" && isRecord(v)) {
        for (const sv of Object.values(v)) {
          if (typeof sv === "string") processString(sv);
        }
      } else if (Array.isArray(v)) {
        for (const item of v) walk(item);
      } else if (isRecord(v)) {
        walk(v);
      }
    }
  }

  walk(root);

  // Deduplicate if a bare file also appeared with commit note (keep the more informative entry)
  const files = Array.from(fileSet).filter((entry) => {
    if (entry.includes(" (commit")) return true;
    return !Array.from(fileSet).some((other) => other.startsWith(`${entry} (commit`));
  });

  return {
    files,
    prs: Array.from(prSet),
  };
}

function cleanArchitectureItem(item: string): string {
  // Replace unexplained acronym "(RSI input)" with plain English.
  return item.replace(/\(RSI input\)/gi, "(feeds human-reviewed general fixes)");
}

function extractNightlyInfo(built: string[]): { badge: string; scripts: number } {
  for (const item of built) {
    const m = item.match(/(\d+)\s+saved\s+scripts/i);
    if (m && /zero-call/i.test(item)) {
      const count = Number(m[1]);
      if (!Number.isFinite(count)) {
        throw new Error(`stats.json invalid nightly script count in "${item}"`);
      }
      return { badge: `${count} scripts nightly, 0 model calls`, scripts: count };
    }
  }
  throw new Error("stats.json missing nightly zero-call replay script count in architecture.built");
}

function loadStats(): AtlasStats {
  if (!isRecord(rawStats)) {
    throw new Error("stats.json root must be an object");
  }
  const root = rawStats as Record<string, unknown>;

  const schema = reqStr(root, "schema", "root");
  const auditedAt = reqStr(root, "audited_at", "root");

  // Head-to-head (dev3, tuned)
  const h2h = reqObj(root, "head_to_head", "root");
  const h2hTaskSet = reqStr(h2h, "task_set", "head_to_head");
  const dev3Sites = reqIntMatch(
    h2hTaskSet,
    /(\d+)\s+public\b[^()]*sites/i,
    "head_to_head site count"
  );
  const h2hModel = cleanModelLabel(reqStr(h2h, "model", "head_to_head")).replace(
    /,?\s*both arms$/i,
    ""
  );

  const denom40 = reqObj(h2h, "denominator_40", "head_to_head");
  const rawArms = reqArr(denom40, "arms", "head_to_head.denominator_40");
  const armMeta: ReadonlyArray<{
    match: string;
    id: HeadToHeadArm["id"];
    plainLabel: string;
    shortLabel: string;
    phaseTag?: "A" | "B" | "C" | "D";
    phaseNote: string;
    encoding: HeadToHeadArm["encoding"];
  }> = [
    {
      match: "browser-use",
      id: "browser_use",
      plainLabel: "browser-use",
      shortLabel: "browser-use",
      phaseNote: "runs fresh every visit",
      encoding: "baseline",
    },
    {
      match: "first write",
      id: "atlas_first",
      plainLabel: "First visit",
      shortLabel: "First visit",
      phaseTag: "A",
      phaseNote: "writes & verifies a script",
      encoding: "first",
    },
    {
      match: "reworded",
      id: "atlas_reworded",
      plainLabel: "Reworded question",
      shortLabel: "Reworded question",
      phaseTag: "B",
      phaseNote: "adapts saved script",
      encoding: "adapt",
    },
    {
      match: "new value",
      id: "atlas_new_value",
      plainLabel: "Same question, new value",
      shortLabel: "Same question, new value",
      phaseTag: "C",
      phaseNote: "reuses script shape",
      encoding: "adapt",
    },
    {
      match: "exact repeat",
      id: "atlas_repeat",
      plainLabel: "Exact repeat",
      shortLabel: "Exact repeat",
      phaseTag: "D",
      phaseNote: "replays saved script",
      encoding: "repeat",
    },
  ];

  const arms: HeadToHeadArm[] = armMeta.map((meta) => {
    const found = rawArms.find(
      (a) => isRecord(a) && typeof a.arm === "string" && a.arm.toLowerCase().includes(meta.match)
    );
    if (!isRecord(found)) {
      throw new Error(`stats.json missing head_to_head arm matching "${meta.match}"`);
    }
    const p = `head_to_head.denominator_40.arms[${meta.id}]`;
    return {
      id: meta.id,
      arm: reqStr(found, "arm", p),
      plainLabel: meta.plainLabel,
      shortLabel: meta.shortLabel,
      phaseTag: meta.phaseTag,
      phaseNote: meta.phaseNote,
      encoding: meta.encoding,
      pass: reqNum(found, "pass", p),
      n: reqNum(found, "n", p),
      pct: optNum(found, "pct", p),
      ci95: optCi(found, "ci95", p),
      wrong: reqNum(found, "wrong", p),
      wrongNote: optStr(found, "wrong_note", p),
      abstainOrFail: optNum(found, "abstain_or_fail", p),
      medianS: reqNum(found, "median_s", p),
      meanS: optNum(found, "mean_s", p),
      p90S: optNum(found, "p90_s", p),
      usdPerTask: reqNum(found, "usd_per_task", p),
      callsPerTask: optNum(found, "calls_per_task", p),
      reusedShape: optStr(found, "reused_shape", p),
      zeroCallRows: optNum(found, "zero_call_rows", p),
      zeroCallPasses: optNum(found, "zero_call_passes", p),
      misses: optStrArr(found, "misses", p),
    };
  });

  const armBu = arms[0];
  const armA = arms[1];
  const armD = arms[4];

  const denom38 = reqObj(h2h, "denominator_38", "head_to_head");
  const parseDenom38 = (key: string, label: string): Denom38Arm => {
    const obj = reqObj(denom38, key, "head_to_head.denominator_38");
    const p = `head_to_head.denominator_38.${key}`;
    return {
      label,
      pass: reqNum(obj, "pass", p),
      n: reqNum(obj, "n", p),
      wrong: reqNum(obj, "wrong", p),
      medianS: reqNum(obj, "median_s", p),
      usdPerTask: reqNum(obj, "usd_per_task", p),
    };
  };
  const denom38Arms: Denom38Arm[] = [
    parseDenom38("browser_use", "browser-use"),
    parseDenom38("atlas_first", "Atlas, first visit"),
    parseDenom38("atlas_repeat", "Atlas, repeat"),
  ];

  const derived = reqObj(h2h, "derived", "head_to_head");
  const repeatVsFirstWriteRatio = formatMultiplier(
    reqStr(derived, "repeat_vs_first_write_median_speedup", "head_to_head.derived")
  );
  const repeatVsBrowserUseSpeedup = formatMultiplier(
    reqStr(derived, "repeat_vs_browser_use_median_speedup", "head_to_head.derived")
  );
  const repeatVsBrowserUseCostRatio = formatMultiplier(
    reqStr(derived, "repeat_vs_browser_use_cost_ratio", "head_to_head.derived")
  );

  // Heldout5
  const heldout = reqObj(root, "heldout", "root");
  const h5r0 = reqObj(heldout, "heldout5_r0", "heldout");
  const h5r10 = reqObj(heldout, "heldout5_r10", "heldout");
  const h5r8 = reqObj(heldout, "heldout5_r8", "heldout");
  const r10Repeat = reqObj(h5r10, "exact_repeat", "heldout.heldout5_r10");

  const r10GraderRaw = reqStr(h5r10, "grader_note", "heldout.heldout5_r10");
  const graderOldChars = reqMatch(r10GraderRaw, /([\d,]+)-char/i, "grader old char limit")[1];
  const graderNewChars = reqMatch(
    r10GraderRaw,
    /to\s+([\d,]+)\s+chars/i,
    "grader new char limit"
  )[1];
  const graderPr = reqMatch(r10GraderRaw, /#\d+/, "grader PR number")[0];

  const h5r0TaskSet = reqStr(h5r0, "task_set", "heldout.heldout5_r0");
  const h5SiteCount = reqIntMatch(h5r0TaskSet, /(\d+)\s+unseen\s+sites/i, "heldout5 site count");
  const r8Title = reqStr(h5r8, "title", "heldout.heldout5_r8");
  const r8CrawlBudgetS = reqIntMatch(r8Title, /(\d+)\s*s\s+crawl\s+budget/i, "r8 crawl budget");

  const r0Round: HeldoutRound = {
    id: "r0",
    codeTag: "r0",
    plainLabel: "First try, untuned (r0)",
    badge: "untuned held-out test",
    isHeldout: true,
    title: reqStr(h5r0, "title", "heldout.heldout5_r0"),
    correct: reqNum(h5r0, "correct_label_exact", "heldout.heldout5_r0"),
    n: reqNum(h5r0, "n", "heldout.heldout5_r0"),
    abstain: reqNum(h5r0, "abstain", "heldout.heldout5_r0"),
    wrong: reqNum(h5r0, "wrong", "heldout.heldout5_r0"),
    pct: reqNum(h5r0, "pct", "heldout.heldout5_r0"),
    ci95: optCi(h5r0, "ci95", "heldout.heldout5_r0"),
    firstContactMedianS: reqNum(h5r0, "first_contact_median_s", "heldout.heldout5_r0"),
    firstContactMaxS: reqNum(h5r0, "first_contact_max_s", "heldout.heldout5_r0"),
    usdRound: reqNum(h5r0, "usd_round", "heldout.heldout5_r0"),
    abstainCause: reqStr(h5r0, "abstain_cause", "heldout.heldout5_r0"),
  };

  const r8Round: HeldoutRound = {
    id: "r8",
    codeTag: "r8",
    plainLabel: `After fixes, ${r8CrawlBudgetS} s crawl budget (r8)`,
    badge: "tuned dev check · not a held-out claim",
    isHeldout: false,
    title: r8Title,
    correct: reqNum(h5r8, "correct_label_exact", "heldout.heldout5_r8"),
    n: reqNum(h5r8, "n", "heldout.heldout5_r8"),
    abstain: reqNum(h5r8, "abstain", "heldout.heldout5_r8"),
    wrong: reqNum(h5r8, "wrong", "heldout.heldout5_r8"),
    firstContactMedianS: reqNum(h5r8, "first_contact_median_s", "heldout.heldout5_r8"),
    firstContactMaxS: reqNum(h5r8, "first_contact_max_s", "heldout.heldout5_r8"),
    usdRound: reqNum(h5r8, "usd_round", "heldout.heldout5_r8"),
  };

  const r10Round: HeldoutRound = {
    id: "r10",
    codeTag: "r10",
    plainLabel: "After fixes + larger page read (r10)",
    badge: "tuned dev check · not a held-out accuracy claim",
    isHeldout: false,
    title: reqStr(h5r10, "title", "heldout.heldout5_r10"),
    correct: reqNum(h5r10, "correct_label_exact", "heldout.heldout5_r10"),
    n: reqNum(h5r10, "n", "heldout.heldout5_r10"),
    abstain: reqNum(h5r10, "abstain", "heldout.heldout5_r10"),
    wrong: reqNum(h5r10, "wrong", "heldout.heldout5_r10"),
    firstContactMedianS: reqNum(h5r10, "first_contact_median_s", "heldout.heldout5_r10"),
    firstContactMaxS: reqNum(h5r10, "first_contact_max_s", "heldout.heldout5_r10"),
    usdRound: reqNum(h5r10, "usd_round", "heldout.heldout5_r10"),
    graderPass8k: reqNum(h5r10, "grader_pass_8k", "heldout.heldout5_r10"),
    graderPass200k: reqNum(h5r10, "grader_pass_200k", "heldout.heldout5_r10"),
    exactRepeat: {
      n: reqNum(r10Repeat, "n", "heldout.heldout5_r10.exact_repeat"),
      pass: reqNum(r10Repeat, "pass", "heldout.heldout5_r10.exact_repeat"),
      labelExactNote: reqStr(r10Repeat, "label_exact_note", "heldout.heldout5_r10.exact_repeat"),
      medianS: reqNum(r10Repeat, "median_s", "heldout.heldout5_r10.exact_repeat"),
      meanS: reqNum(r10Repeat, "mean_s", "heldout.heldout5_r10.exact_repeat"),
      maxS: reqNum(r10Repeat, "max_s", "heldout.heldout5_r10.exact_repeat"),
      modelCalls: reqNum(r10Repeat, "model_calls", "heldout.heldout5_r10.exact_repeat"),
    },
  };

  const new15 = reqObj(heldout, "new15", "heldout");
  const h6Raw = reqObj(heldout, "heldout6", "heldout");
  const h6Path = "heldout.heldout6";
  const h6DateRaw = reqStr(h6Raw, "date", h6Path);
  const h6MissSitesObj = reqObj(h6Raw, "miss_sites", h6Path);
  const h6MissSites: Heldout6MissSite[] = Object.entries(h6MissSitesObj).map(([site, count]) => {
    if (typeof count !== "number" || !Number.isFinite(count)) {
      throw new Error(`stats.json invalid miss count at ${h6Path}.miss_sites.${site}`);
    }
    return { site, misses: count };
  });

  const heldout6: Heldout6Data = {
    status: reqStr(h6Raw, "status", h6Path),
    round: reqStr(h6Raw, "round", h6Path),
    tuned: reqBool(h6Raw, "tuned", h6Path),
    date: h6DateRaw,
    shortDate: formatShortDate(h6DateRaw),
    model: cleanModelLabel(reqStr(h6Raw, "model", h6Path)),
    code: reqStr(h6Raw, "code", h6Path),
    set: reqStr(h6Raw, "set", h6Path),
    protocol: reqStr(h6Raw, "protocol", h6Path),
    grader: reqStr(h6Raw, "grader", h6Path),
    n: reqNum(h6Raw, "n", h6Path),
    graderPass: reqNum(h6Raw, "grader_pass", h6Path),
    pct: reqNum(h6Raw, "pct", h6Path),
    abstain: reqNum(h6Raw, "abstain", h6Path),
    wrong: reqNum(h6Raw, "wrong", h6Path),
    labelExact: reqNum(h6Raw, "label_exact", h6Path),
    pageCheckFail: reqNum(h6Raw, "label_exact_but_url_fail", h6Path),
    falseAccept: reqNum(h6Raw, "false_accept", h6Path),
    external: reqNum(h6Raw, "external", h6Path),
    sites: reqNum(h6Raw, "sites", h6Path),
    sitesAllVariantsPassed: reqNum(h6Raw, "sites_all_variants_passed", h6Path),
    missSites: h6MissSites,
    phaseAFirstVisitMedianS: reqNum(h6Raw, "phase_A_first_visit_median_s", h6Path),
    automapMedianS: reqNum(h6Raw, "automap_median_s", h6Path),
    crawlBudgetS: reqNum(h6Raw, "crawl_budget_s", h6Path),
    phaseBMedianS: reqNum(h6Raw, "phase_B_median_s", h6Path),
    phaseCMedianS: reqNum(h6Raw, "phase_C_median_s", h6Path),
    allRowsMedianS: reqNum(h6Raw, "all_rows_median_s", h6Path),
    warmN: reqNum(h6Raw, "warm_n", h6Path),
    warmPass: reqNum(h6Raw, "warm_pass", h6Path),
    warmMedianS: reqNum(h6Raw, "warm_median_s", h6Path),
    warmZeroCallCount: reqNum(h6Raw, "warm_0_call_count", h6Path),
    warmZeroCallMedianS: reqNum(h6Raw, "warm_0_call_median_s", h6Path),
    modelCallsR0: reqNum(h6Raw, "model_calls_r0", h6Path),
    usdNotionalR0: reqNum(h6Raw, "usd_notional_r0", h6Path),
    modelCallsTotal: reqNum(h6Raw, "model_calls_total", h6Path),
    usdNotionalTotal: reqNum(h6Raw, "usd_notional_total", h6Path),
    tasksOver4Calls: reqNum(h6Raw, "tasks_over_4_calls", h6Path),
    headline: reqStr(h6Raw, "headline", h6Path),
    caveats: reqStrArr(h6Raw, "caveats", h6Path),
  };

  // Look fallback
  const look = reqObj(root, "look_fallback", "root");
  const lookBefore = reqObj(look, "before_ladder", "look_fallback");
  const lookV1 = reqObj(look, "ladder_v1", "look_fallback");
  const lookAfter = reqObj(look, "ladder_plus_general_fix", "look_fallback");
  const lookCost = reqObj(look, "per_escalation_cost", "look_fallback");
  const lookStatus = reqStr(look, "status", "look_fallback");
  const lookPrNumber = reqMatch(lookStatus, /#\d+/, "look_fallback PR number")[0];
  const lookMerged = /merged/i.test(lookStatus);
  const lookPrTag = `${lookMerged ? "merged" : "draft"} ${lookPrNumber}, off by default`;
  const lookCi = optCi(lookAfter, "ci95", "look_fallback.ladder_plus_general_fix");
  if (!lookCi) throw new Error("stats.json missing look_fallback.ladder_plus_general_fix.ci95");

  // Architecture
  const arch = reqObj(root, "architecture", "root");
  const archBuilt = reqStrArr(arch, "built", "architecture").map(cleanArchitectureItem);
  const archRoadmap = reqStrArr(arch, "roadmap_not_built", "architecture");
  const nightlyInfo = extractNightlyInfo(archBuilt);

  // Live paired comparison (grokbot_comparison)
  const grokbotComparison = parseGrokBotComparison(root);

  // Provenance files (active rendered sections only) and Related PRs
  const provenance = extractProvenance({
    head_to_head: { sources: reqObj(h2h, "sources", "head_to_head") },
    heldout,
    look_fallback: look,
  });

  // PR status
  const prStatus = reqObj(root, "pr_status", "root");
  const openDraftPrs = reqArr(prStatus, "open_draft", "pr_status").map((n) => `#${n}`);
  const mergedPrs = reqArr(prStatus, "merged_to_main", "pr_status").map((n) => `#${n}`);
  const prAsOf = reqStr(prStatus, "as_of", "pr_status");

  return {
    schema,
    auditedAt,
    hero: {
      firstVisit: armA,
      browserUse: armBu,
      repeat: armD,
      firstWriteMedianS: armA.medianS,
      repeatMedianS: armD.medianS,
      firstWriteVsRepeatRatio: repeatVsFirstWriteRatio,
      repeatVsBuSpeedup: repeatVsBrowserUseSpeedup,
      repeatVsBuCostRatio: repeatVsBrowserUseCostRatio,
      dev3N: armBu.n,
      dev3Sites,
      dev3Model: h2hModel,
      r0Wrong: r0Round.wrong,
      r0Correct: r0Round.correct,
      r0N: r0Round.n,
      r0Abstain: r0Round.abstain,
      r0Model: cleanModelLabel(reqStr(h5r0, "model", "heldout.heldout5_r0")),
      h6Wrong: heldout6.wrong,
      h6Correct: heldout6.graderPass,
      h6N: heldout6.n,
      h6Abstain: heldout6.abstain,
      h6PageCheckFail: heldout6.pageCheckFail,
      h6Model: heldout6.model,
      h6FirstVisitS: heldout6.phaseAFirstVisitMedianS,
      heldoutWrongTotal: r0Round.wrong + heldout6.wrong,
      heldoutTotalRuns: r0Round.n + heldout6.n,
      heldoutTotalSites: h5SiteCount + heldout6.sites,
    },
    headToHead: {
      title: reqStr(h2h, "title", "head_to_head"),
      date: reqStr(h2h, "date", "head_to_head"),
      model: h2hModel,
      taskSet: h2hTaskSet,
      dev3Sites,
      grader: reqStr(h2h, "grader", "head_to_head"),
      arms,
      denom38Note: reqStr(denom38, "note", "head_to_head.denominator_38"),
      denom38Arms,
      repeatVsFirstWriteRatio,
      repeatVsBrowserUseSpeedup,
      repeatVsBrowserUseCostRatio,
    },
    heldout5: {
      date: cleanDateLabel(reqStr(h5r0, "date", "heldout.heldout5_r0")),
      shortDate: formatShortDate(reqStr(h5r0, "date", "heldout.heldout5_r0")),
      model: cleanModelLabel(reqStr(h5r0, "model", "heldout.heldout5_r0")),
      taskSet: h5r0TaskSet,
      siteCount: h5SiteCount,
      graderOldChars,
      graderNewChars,
      graderPr,
      rounds: [r0Round, r8Round, r10Round],
      new15: {
        title: reqStr(new15, "title", "heldout.new15"),
        date: reqStr(new15, "date", "heldout.new15"),
        model: cleanModelLabel(reqStr(new15, "model", "heldout.new15")),
        total: reqStr(new15, "total", "heldout.new15"),
        falseAccepts: reqNum(new15, "false_accepts", "heldout.new15"),
        caveat: reqStr(new15, "caveat", "heldout.new15"),
      },
    },
    heldout6,
    grokbotComparison,
    lookFallback: {
      prTag: lookPrTag,
      prNumber: lookPrNumber,
      model: cleanModelLabel(reqStr(look, "model", "look_fallback")),
      taskSet: reqStr(look, "task_set", "look_fallback"),
      beforePass: reqNum(lookBefore, "pass", "look_fallback.before_ladder"),
      v1Pass: reqNum(lookV1, "pass", "look_fallback.ladder_v1"),
      afterPass: reqNum(lookAfter, "pass", "look_fallback.ladder_plus_general_fix"),
      n: reqNum(lookAfter, "n", "look_fallback.ladder_plus_general_fix"),
      ci95: lookCi,
      wrong: reqNum(lookAfter, "wrong", "look_fallback.ladder_plus_general_fix"),
      abstainAfter: reqNum(lookAfter, "abstain", "look_fallback.ladder_plus_general_fix"),
      compositeNote: reqStr(lookAfter, "composite_note", "look_fallback.ladder_plus_general_fix"),
      extraCallsMean: reqNum(lookCost, "extra_calls_mean", "look_fallback.per_escalation_cost"),
      extraSMean: reqNum(lookCost, "extra_s_mean", "look_fallback.per_escalation_cost"),
      safetyExample: reqStr(look, "safety_example", "look_fallback"),
    },
    architecture: {
      built: archBuilt,
      roadmapNotBuilt: archRoadmap,
      nightlyReplayBadge: nightlyInfo.badge,
      nightlyReplayScripts: nightlyInfo.scripts,
    },
    draftPrList: openDraftPrs,
    mergedPrList: mergedPrs,
    prAsOf,
    provenanceFiles: provenance.files,
    relatedPrs: provenance.prs,
  };
}

export const stats: AtlasStats = loadStats();
