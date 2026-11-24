import rawStats from "@/data/stats.json";
import {
  cleanDateLabel,
  cleanModelLabel,
  formatMultiplier,
  formatShortDate,
  sanitizeSourcePath,
  shortenSha256,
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

function nullableStr(obj: Record<string, unknown>, key: string, path: string): string | null {
  const v = obj[key];
  if (v === null) return null;
  if (typeof v !== "string") throw new Error(`stats.json invalid nullable string at ${path}.${key}`);
  return v;
}

function reqNum(obj: Record<string, unknown>, key: string, path: string): number {
  const v = obj[key];
  if (typeof v !== "number" || !Number.isFinite(v)) {
    throw new Error(`stats.json missing finite number at ${path}.${key}`);
  }
  return v;
}


function nullableNum(obj: Record<string, unknown>, key: string, path: string): number | null {
  const v = obj[key];
  if (v === null) return null;
  if (typeof v !== "number" || !Number.isFinite(v)) {
    throw new Error(`stats.json invalid nullable number at ${path}.${key}`);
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

export interface ReplayConfig {
  config: string;
  shortLabel: string;
  detailNote?: string;
  pass: string;
  medianS: number;
  p90S: number;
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

export interface MappedSite {
  site: string;
  shortSite: string;
  pages: number;
  wallS: number;
  templates: number;
  mapVersion: number;
  actions?: string[];
  note?: string;
}

export interface LiveDemoAttempt {
  wallS: number;
  modelCalls: number;
  status: string;
  answer: string | null;
  path: string | null;
  finalUrl: string | null;
}

export interface LiveDemoRow {
  id: string;
  site: string;
  kind: string;
  task: string;
  cold: LiveDemoAttempt | null;
  warm: LiveDemoAttempt | null;
  note: string;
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

export interface IndependentCheck {
  host: string;
  siteLabel: string;
  plainSummary: string;
  technicalDetail: string;
}

export interface LiveDemoData {
  status: string;
  run: string;
  date: string;
  model: string;
  code: string;
  prNumber: string;
  timingNote: string;
  summary: {
    sites: number;
    sitesPassed: number;
    sitesNotVerified: number;
    wrong: number;
    tasks: number;
    tasksPassed: number;
    tasksNotVerified: number;
    tasksStoppedByBudget: number;
    zeroCallRepeats: number;
    repeatsAttempted: number;
    modelCallsTotal: number;
    callCap: number;
    usdNotionalTotal: number;
    sitesMappedModelCalls: number;
    hallucinatedOrUngrounded: number;
    failedAttemptCalls: number;
  };
  scoreText: {
    afterFixes: string;
    wrong: string;
    repeats: string;
  };
  rows: LiveDemoRow[];
  independentChecks: IndependentCheck[];
  caveats: string[];
}


export interface AgentComparisonAttempt {
  wallS: number | null;
  modelCalls: number | null;
  usd: number | null;
  status: string;
  answer: string | null;
  path: string | null;
  unmeasuredReason: string | null;
}

export interface AgentComparisonRow {
  id: string;
  site: string;
  atlasCold: AgentComparisonAttempt;
  atlasWarm: AgentComparisonAttempt;
  ownCold: AgentComparisonAttempt;
  ownWarm: AgentComparisonAttempt;
}

export interface AgentComparisonArm {
  label: string;
  hostNote: string;
  firstTotalWallS: number;
  firstMedianWallS: number;
  firstTotalUsd: number;
  firstModelCalls: number;
  repeatTotalWallS: number | null;
  repeatMedianWallS: number | null;
  repeatTotalUsd: number | null;
  repeatModelCalls: number | null;
  repeatUnmeasuredReason: string | null;
  sitesVerified: number;
  sites: number;
  wrong: number;
  abstains: number;
  unverified: number;
  zeroCallRepeats: number | null;
  repeatsAttempted: number | null;
  followupWallS: number | null;
  followupModelCalls: number | null;
  followupUsd: number | null;
  totalUsd: number;
  totalModelCalls: number;
  callCap: number;
}

export interface AgentComparisonPerTaskUsd {
  id: string;
  site: string;
  atlasFirstUsd: number | null;
  atlasRepeatOrFollowupUsd: number | null;
  ownFirstUsd: number | null;
  ownRepeatOrFollowupUsd: number | null;
  note?: string;
}

export interface AgentComparisonData {
  date: string;
  atlasWindow: string;
  ownWindow: string;
  ownRepeatWindow: string;
  windowNote: string;
  model: string;
  protocol: string;
  atlasCode: string;
  ownLabel: string;
  atlasLabel: string;
  usdNote: string;
  callCapPerArm: number;
  ownRepeatSessionCallCap: number;
  ownRepeatSessionModelCalls: number;
  ownRepeatSessionNote: string;
  atlas: AgentComparisonArm;
  own: AgentComparisonArm;
  speedupOwnRepeatOverAtlasRepeat: number | null;
  speedupOwnRepeatMedianOverAtlasRepeatMedian: number | null;
  costMultiplierOwnRepeatOverAtlasRepeat: number | null;
  costMultiplierOwnRepeatMedianOverAtlasRepeatMedian: number | null;
  comparisonUnmeasuredReason: string | null;
  costMultiplierNote: string;
  perTaskUsd: AgentComparisonPerTaskUsd[];
  rows: AgentComparisonRow[];
  followUp: {
    id: string;
    site: string;
    task: string;
    atlas: AgentComparisonAttempt;
    own: AgentComparisonAttempt;
  };
  gradingNote: string;
  caveats: string[];
}

export interface HybridWarmDemoRow {
  id: string;
  site: string;
  task: string;
  status: string;
  wallS: number;
  modelCalls: number;
  usd: number;
  answer: string;
  note?: string;
}

export interface HybridWarmDemoData {
  date: string;
  time: string;
  code: string;
  model: string;
  scope: string;
  policy: string;
  budgetS: number;
  sitesPassed: number;
  sitesRun: number;
  modelCallsTotal: number;
  usdTotal: number;
  totalWallS: number;
  medianWallS: number;
  tvRepairCalls: number;
  tvRepairWallS: number;
  rows: HybridWarmDemoRow[];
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
    replayBestMedianS: number;
    replayBestP90S: number;
    replayRows: number;
    h6WarmZeroCallMedianS: number;
    demo5Usd: number;
    demo5ModelCalls: number;
    demo5Pages: number;
    demo5Sites: number;
    demo5WallMin: number;
    wolframAtlasMedianS: number;
    wolframBaselineMedianS: number;
    wolframNTasks: number;
    wolframBothCorrect: string;
    wolframSpeedup: string;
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
    prebuiltMappingUsd: number;
    prebuiltMappingMinutes: number;
    prebuiltMappingSites: number;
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
  mapping: {
    crawlBudgetS: number;
    crawlBudgetPr: string;
    date: string;
    sites: number;
    sitesMappedOk: number;
    pages: number;
    modelCalls: number;
    usd: number;
    wallS: number;
    wallMin: number;
    caveat: string;
    firstContactSummary: string;
    perSite: MappedSite[];
  };
  replayBench: {
    rows: number;
    modelCalls: number;
    configs: ReplayConfig[];
  };
  liveDemo: LiveDemoData;
  agentComparison: AgentComparisonData;
  hybridWarmDemo: HybridWarmDemoData;
  breakeven: {
    title: string;
    capUsd: number;
    wolframTotalRows: number;
    firstContactS: number;
    perTaskAtlasS: number;
    perTaskAtlasBasis: string;
    perTaskBaselineS: number;
    perTaskBaselineBasis: string;
    timeCrossingTask: number;
    costCrossingTask: number;
    altNote: string;
    label: string;
    matchedWolfram: {
      nTasks: number;
      atlasMedianS: number;
      baselineMedianS: number;
      bothCorrect: string;
      speedup: string;
    };
    baselineAll3Sites: {
      n: number;
      pass: number;
      wrong: number;
    };
  };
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
  wrongAnswerHistory: {
    totalBeforeFixes: number;
    mongodbRows: number;
    sharedScriptPatchRows: number;
    esoFalseAcceptRows: number;
  };
  draftPrList: string[];
  mergedPrList: string[];
  openDraftNote: string;
  prAsOf: string;
  provenanceFiles: string[];
  relatedPrs: string[];
}

function parseAttempt(raw: unknown, path: string): LiveDemoAttempt | null {
  if (raw === null || raw === undefined) return null;
  if (!isRecord(raw)) throw new Error(`stats.json invalid attempt at ${path}`);
  return {
    wallS: reqNum(raw, "wall_s", path),
    modelCalls: reqNum(raw, "model_calls", path),
    status: reqStr(raw, "status", path),
    answer: nullableStr(raw, "answer", path),
    path: nullableStr(raw, "path", path),
    finalUrl: nullableStr(raw, "final_url", path),
  };
}

function shortenSiteName(site: string): string {
  if (site.includes("wikipedia")) return "Wikipedia";
  if (site.includes("prezzo")) return "Prezzo";
  if (site.includes("thepihut")) return "The Pi Hut";
  if (site.includes("teaching-vacancies")) return "Teaching Vacancies";
  if (site.includes("gov.uk")) return "GOV.UK";
  return site;
}

function parseReplayConfig(raw: unknown, path: string): ReplayConfig {
  if (!isRecord(raw)) throw new Error(`stats.json invalid replay config at ${path}`);
  const config = reqStr(raw, "config", path);
  const parenMatch = config.match(/^([^(]+)\((.+)\)$/);
  const shortLabel = parenMatch ? parenMatch[1].trim() : config;
  const detailNote = parenMatch ? parenMatch[2].trim() : undefined;
  return {
    config,
    shortLabel,
    detailNote,
    pass: reqStr(raw, "pass", path),
    medianS: reqNum(raw, "median_s", path),
    p90S: reqNum(raw, "p90_s", path),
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

  const replayBench = reqObj(h2h, "replay_bench", "head_to_head");
  const replayConfigs = reqArr(replayBench, "configs", "head_to_head.replay_bench").map(
    (item, idx) => parseReplayConfig(item, `head_to_head.replay_bench.configs[${idx}]`)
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

  // Mapping
  const mapping = reqObj(root, "mapping", "root");
  const mappingHowRaw = reqStr(mapping, "how", "mapping");
  const crawlBudgetS = reqIntMatch(mappingHowRaw, /(\d+)\s*s\s+budget/i, "mapping crawl budget");
  const crawlBudgetPr = reqMatch(mappingHowRaw, /#\d+/, "mapping crawl budget PR")[0];
  const demo5 = reqObj(mapping, "demo5", "mapping");
  const history = reqObj(mapping, "history", "mapping");
  const dev3Hist = reqObj(history, "dev3_model_assisted_mapping", "mapping.history");

  const perSite: MappedSite[] = reqArr(demo5, "per_site", "mapping.demo5").map((item, idx) => {
    if (!isRecord(item)) throw new Error(`stats.json invalid per_site[${idx}]`);
    const p = `mapping.demo5.per_site[${idx}]`;
    const site = reqStr(item, "site", p);
    return {
      site,
      shortSite: shortenSiteName(site),
      pages: reqNum(item, "pages", p),
      wallS: reqNum(item, "wall_s", p),
      templates: reqNum(item, "templates", p),
      mapVersion: reqNum(item, "map_version", p),
      actions: optStrArr(item, "actions", p),
      note: optStr(item, "note", p),
    };
  });

  const demo5CaveatRaw = reqStr(demo5, "caveat", "mapping.demo5");
  const demo5CaveatClean = demo5CaveatRaw.replace(/\bwall_s\b/g, "Wall time");

  // Breakeven
  const be = reqObj(root, "breakeven", "root");
  const beCurve = reqObj(be, "curve_for_chart", "breakeven");
  const beMatched = reqObj(be, "matched_wolfram", "breakeven");
  const beBaseAll = reqObj(be, "baseline_all_3_sites", "breakeven");
  const beCoverageRaw = reqStr(be, "coverage_caveat", "breakeven");
  const capUsd = Number(reqMatch(beCoverageRaw, /\$(\d+(?:\.\d+)?)/, "breakeven cap USD")[1]);
  if (!Number.isFinite(capUsd)) {
    throw new Error(`stats.json invalid breakeven cap USD in "${beCoverageRaw}"`);
  }
  const wolframTotalRows = reqIntMatch(
    beCoverageRaw,
    /all\s+(\d+)\s+Wolfram/i,
    "breakeven Wolfram row count"
  );
  const beAltRaw = reqStr(beCurve, "alt", "breakeven.curve_for_chart");
  const beAltClean = beAltRaw.replace(/\s*Label the chart.*$/i, "").trim();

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

  // Live 5-site demo (RUN 2)
  const liveRaw = reqObj(root, "live_demo_5site", "root");
  const liveCode = reqStr(liveRaw, "code", "live_demo_5site");
  const livePrNumber = reqMatch(liveCode, /#\d+/, "live_demo_5site PR number")[0];
  const liveSum = reqObj(liveRaw, "summary", "live_demo_5site");
  const liveScoreText = reqObj(liveRaw, "score_text", "live_demo_5site");
  const liveChecksRaw = reqObj(liveRaw, "independent_checks", "live_demo_5site");

  const liveRows: LiveDemoRow[] = reqArr(liveRaw, "rows", "live_demo_5site").map((r, idx) => {
    if (!isRecord(r)) throw new Error(`stats.json invalid live_demo_5site.rows[${idx}]`);
    const p = `live_demo_5site.rows[${idx}]`;
    return {
      id: reqStr(r, "id", p),
      site: reqStr(r, "site", p),
      kind: reqStr(r, "kind", p),
      task: reqStr(r, "task", p),
      cold: parseAttempt(r.cold, `${p}.cold`),
      warm: parseAttempt(r.warm, `${p}.warm`),
      note: reqStr(r, "note", p),
    };
  });

  const formatIndependentCheck = (host: string, rawVal: string): IndependentCheck => {
    const siteLabel = shortenSiteName(host);
    let plainSummary = "Checked independently against the live site.";
    let technicalDetail = shortenSha256(rawVal);

    if (host.includes("gov.uk") && !host.includes("teaching-vacancies")) {
      plainSummary = "we downloaded the same file ourselves; size and checksum match.";
    } else if (host.includes("teaching-vacancies")) {
      plainSummary =
        "we ran the same search independently; the top job and all four returned fields match.";
    } else if (host.includes("thepihut")) {
      plainSummary =
        "the store's own search confirms this is the cheapest in-stock HDMI cable and Atlas stopped at the cart.";
    } else if (host.includes("prezzo")) {
      plainSummary =
        "the script fills the restaurant, date, guests and time, then clicks Check availability; no details were entered and nothing was booked.";
      technicalDetail = technicalDetail.replace(
        /\(type_and_pick[^)]*\)/i,
        "(fills restaurant, date, guests and time, then clicks 'Check availability')"
      );
    }

    return {
      host,
      siteLabel,
      plainSummary,
      technicalDetail,
    };
  };

  const independentChecks: IndependentCheck[] = Object.entries(liveChecksRaw).map(([host, val]) => {
    if (typeof val !== "string" || val.length === 0) {
      throw new Error(`stats.json invalid independent_checks.${host}`);
    }
    return formatIndependentCheck(host, val);
  });

  const liveDemo: LiveDemoData = {
    status: reqStr(liveRaw, "status", "live_demo_5site"),
    run: reqStr(liveRaw, "run", "live_demo_5site"),
    date: reqStr(liveRaw, "date", "live_demo_5site"),
    model: cleanModelLabel(reqStr(liveRaw, "model", "live_demo_5site")),
    code: liveCode,
    prNumber: livePrNumber,
    timingNote: reqStr(liveRaw, "timing_note", "live_demo_5site"),
    summary: {
      sites: reqNum(liveSum, "sites", "live_demo_5site.summary"),
      sitesPassed: reqNum(liveSum, "sites_passed", "live_demo_5site.summary"),
      sitesNotVerified: reqNum(liveSum, "sites_not_verified", "live_demo_5site.summary"),
      wrong: reqNum(liveSum, "wrong", "live_demo_5site.summary"),
      tasks: reqNum(liveSum, "tasks", "live_demo_5site.summary"),
      tasksPassed: reqNum(liveSum, "tasks_passed", "live_demo_5site.summary"),
      tasksNotVerified: reqNum(liveSum, "tasks_not_verified", "live_demo_5site.summary"),
      tasksStoppedByBudget: reqNum(liveSum, "tasks_stopped_by_budget", "live_demo_5site.summary"),
      zeroCallRepeats: reqNum(liveSum, "zero_call_repeats", "live_demo_5site.summary"),
      repeatsAttempted: reqNum(liveSum, "repeats_attempted", "live_demo_5site.summary"),
      modelCallsTotal: reqNum(liveSum, "model_calls_total", "live_demo_5site.summary"),
      callCap: reqNum(liveSum, "call_cap", "live_demo_5site.summary"),
      usdNotionalTotal: reqNum(liveSum, "usd_notional_total", "live_demo_5site.summary"),
      sitesMappedModelCalls: reqNum(
        liveSum,
        "sites_mapped_model_calls",
        "live_demo_5site.summary"
      ),
      hallucinatedOrUngrounded: reqNum(
        liveSum,
        "hallucinated_or_ungrounded",
        "live_demo_5site.summary"
      ),
      failedAttemptCalls: reqNum(liveSum, "failed_attempt_calls", "live_demo_5site.summary"),
    },
    scoreText: {
      afterFixes: reqStr(liveScoreText, "after_fixes", "live_demo_5site.score_text"),
      wrong: reqStr(liveScoreText, "wrong", "live_demo_5site.score_text"),
      repeats: reqStr(liveScoreText, "repeats", "live_demo_5site.score_text"),
    },
    rows: liveRows,
    independentChecks,
    caveats: reqStrArr(liveRaw, "caveats", "live_demo_5site"),
  };


  const cmpRaw = reqObj(root, "agent_comparison", "root");
  const parseCmpAttempt = (raw: unknown, path: string): AgentComparisonAttempt => {
    if (!isRecord(raw)) throw new Error(`stats.json invalid attempt at ${path}`);
    return {
      wallS: nullableNum(raw, "wall_s", path),
      modelCalls: nullableNum(raw, "model_calls", path),
      usd: nullableNum(raw, "usd", path),
      status: reqStr(raw, "status", path),
      answer: nullableStr(raw, "answer", path),
      path: nullableStr(raw, "path", path),
      unmeasuredReason: nullableStr(raw, "unmeasured_reason", path),
    };
  };
  const parseCmpArm = (raw: Record<string, unknown>, path: string): AgentComparisonArm => ({
    label: reqStr(raw, "label", path),
    hostNote: reqStr(raw, "host_note", path),
    firstTotalWallS: reqNum(raw, "first_total_wall_s", path),
    firstMedianWallS: reqNum(raw, "first_median_wall_s", path),
    firstTotalUsd: reqNum(raw, "first_total_usd", path),
    firstModelCalls: reqNum(raw, "first_model_calls", path),
    repeatTotalWallS: nullableNum(raw, "repeat_total_wall_s", path),
    repeatMedianWallS: nullableNum(raw, "repeat_median_wall_s", path),
    repeatTotalUsd: nullableNum(raw, "repeat_total_usd", path),
    repeatModelCalls: nullableNum(raw, "repeat_model_calls", path),
    repeatUnmeasuredReason: nullableStr(raw, "repeat_unmeasured_reason", path),
    sitesVerified: reqNum(raw, "sites_verified", path),
    sites: reqNum(raw, "sites", path),
    wrong: reqNum(raw, "wrong", path),
    abstains: reqNum(raw, "abstains", path),
    unverified: reqNum(raw, "unverified", path),
    zeroCallRepeats: nullableNum(raw, "zero_call_repeats", path),
    repeatsAttempted: nullableNum(raw, "repeats_attempted", path),
    followupWallS: nullableNum(raw, "followup_wall_s", path),
    followupModelCalls: nullableNum(raw, "followup_model_calls", path),
    followupUsd: nullableNum(raw, "followup_usd", path),
    totalUsd: reqNum(raw, "total_usd", path),
    totalModelCalls: reqNum(raw, "total_model_calls", path),
    callCap: reqNum(raw, "call_cap", path),
  });
  const cmpAtlas = parseCmpArm(reqObj(cmpRaw, "atlas", "agent_comparison"), "agent_comparison.atlas");
  const cmpOwn = parseCmpArm(reqObj(cmpRaw, "own", "agent_comparison"), "agent_comparison.own");
  const cmpFollow = reqObj(cmpRaw, "follow_up", "agent_comparison");
  const agentComparison: AgentComparisonData = {
    date: reqStr(cmpRaw, "date", "agent_comparison"),
    atlasWindow: reqStr(cmpRaw, "atlas_window", "agent_comparison"),
    ownWindow: reqStr(cmpRaw, "own_window", "agent_comparison"),
    ownRepeatWindow: reqStr(cmpRaw, "own_repeat_window", "agent_comparison"),
    windowNote: reqStr(cmpRaw, "window_note", "agent_comparison"),
    model: cleanModelLabel(reqStr(cmpRaw, "model", "agent_comparison")),
    protocol: reqStr(cmpRaw, "protocol", "agent_comparison"),
    atlasCode: reqStr(cmpRaw, "atlas_code", "agent_comparison"),
    ownLabel: reqStr(cmpRaw, "own_label", "agent_comparison"),
    atlasLabel: reqStr(cmpRaw, "atlas_label", "agent_comparison"),
    usdNote: reqStr(cmpRaw, "usd_note", "agent_comparison"),
    callCapPerArm: reqNum(cmpRaw, "call_cap_per_arm", "agent_comparison"),
    ownRepeatSessionCallCap: reqNum(cmpRaw, "own_repeat_session_call_cap", "agent_comparison"),
    ownRepeatSessionModelCalls: reqNum(cmpRaw, "own_repeat_session_model_calls", "agent_comparison"),
    ownRepeatSessionNote: reqStr(cmpRaw, "own_repeat_session_note", "agent_comparison"),
    atlas: cmpAtlas,
    own: cmpOwn,
    speedupOwnRepeatOverAtlasRepeat: nullableNum(
      cmpRaw,
      "speedup_own_repeat_s_over_atlas_repeat_s",
      "agent_comparison"
    ),
    speedupOwnRepeatMedianOverAtlasRepeatMedian: nullableNum(
      cmpRaw,
      "speedup_own_repeat_median_s_over_atlas_repeat_median_s",
      "agent_comparison"
    ),
    costMultiplierOwnRepeatOverAtlasRepeat: nullableNum(
      cmpRaw,
      "cost_multiplier_own_repeat_usd_over_atlas_repeat_usd",
      "agent_comparison"
    ),
    costMultiplierOwnRepeatMedianOverAtlasRepeatMedian: nullableNum(
      cmpRaw,
      "cost_multiplier_own_repeat_median_usd_over_atlas_repeat_median_usd",
      "agent_comparison"
    ),
    comparisonUnmeasuredReason: nullableStr(
      cmpRaw,
      "comparison_unmeasured_reason",
      "agent_comparison"
    ),
    costMultiplierNote: reqStr(cmpRaw, "cost_multiplier_note", "agent_comparison"),
    perTaskUsd: reqArr(cmpRaw, "per_task_usd", "agent_comparison").map((item, idx) => {
      if (!isRecord(item)) throw new Error(`stats.json invalid agent_comparison.per_task_usd[${idx}]`);
      const p = `agent_comparison.per_task_usd[${idx}]`;
      return {
        id: reqStr(item, "id", p),
        site: reqStr(item, "site", p),
        atlasFirstUsd: nullableNum(item, "atlas_first_usd", p),
        atlasRepeatOrFollowupUsd: nullableNum(item, "atlas_repeat_or_followup_usd", p),
        ownFirstUsd: nullableNum(item, "own_first_usd", p),
        ownRepeatOrFollowupUsd: nullableNum(item, "own_repeat_or_followup_usd", p),
        note: optStr(item, "note", p),
      };
    }),
    rows: reqArr(cmpRaw, "rows", "agent_comparison").map((item, idx) => {
      if (!isRecord(item)) throw new Error(`stats.json invalid agent_comparison.rows[${idx}]`);
      const p = `agent_comparison.rows[${idx}]`;
      return {
        id: reqStr(item, "id", p),
        site: reqStr(item, "site", p),
        atlasCold: parseCmpAttempt(item.atlas_cold, `${p}.atlas_cold`),
        atlasWarm: parseCmpAttempt(item.atlas_warm, `${p}.atlas_warm`),
        ownCold: parseCmpAttempt(item.own_cold, `${p}.own_cold`),
        ownWarm: parseCmpAttempt(item.own_warm, `${p}.own_warm`),
      };
    }),
    followUp: {
      id: reqStr(cmpFollow, "id", "agent_comparison.follow_up"),
      site: reqStr(cmpFollow, "site", "agent_comparison.follow_up"),
      task: reqStr(cmpFollow, "task", "agent_comparison.follow_up"),
      atlas: parseCmpAttempt(cmpFollow.atlas, "agent_comparison.follow_up.atlas"),
      own: parseCmpAttempt(cmpFollow.own, "agent_comparison.follow_up.own"),
    },
    gradingNote: reqStr(cmpRaw, "grading_note", "agent_comparison"),
    caveats: reqStrArr(cmpRaw, "caveats", "agent_comparison"),
  };

  // Hybrid warm replay prototype demo
  const hwdRaw = reqObj(root, "hybrid_warm_demo", "root");
  const hwdPath = "hybrid_warm_demo";
  const hwdRows: HybridWarmDemoRow[] = reqArr(hwdRaw, "rows", hwdPath).map((item, idx) => {
    if (!isRecord(item)) throw new Error(`stats.json invalid ${hwdPath}.rows[${idx}]`);
    const p = `${hwdPath}.rows[${idx}]`;
    return {
      id: reqStr(item, "id", p),
      site: reqStr(item, "site", p),
      task: reqStr(item, "task", p),
      status: reqStr(item, "status", p),
      wallS: reqNum(item, "wall_s", p),
      modelCalls: reqNum(item, "model_calls", p),
      usd: reqNum(item, "usd", p),
      answer: reqStr(item, "answer", p),
      note: optStr(item, "note", p),
    };
  });
  const tvHybridRow = hwdRows.find((r) => r.id === "tv_job");
  if (!tvHybridRow || !tvHybridRow.note) {
    throw new Error("stats.json missing hybrid_warm_demo tv_job repair note");
  }
  const tvRepairMatch = reqMatch(
    tvHybridRow.note,
    /\((\d+)\s+model\s+calls,\s+([\d.]+)\s*s\b/i,
    "hybrid_warm_demo tv_job repair stats"
  );
  const tvRepairCalls = Number(tvRepairMatch[1]);
  const tvRepairWallS = Number(tvRepairMatch[2]);
  if (!Number.isFinite(tvRepairCalls) || !Number.isFinite(tvRepairWallS)) {
    throw new Error(`stats.json invalid hybrid_warm_demo tv_job repair stats in "${tvHybridRow.note}"`);
  }
  const hwdDateRaw = reqStr(hwdRaw, "date", hwdPath);
  const hwdDate = reqMatch(hwdDateRaw, /^(\d{4}-\d{2}-\d{2})/, "hybrid_warm_demo date")[1];
  const hybridWarmDemo: HybridWarmDemoData = {
    date: hwdDate,
    time: reqStr(hwdRaw, "time", hwdPath),
    code: reqStr(hwdRaw, "code", hwdPath),
    model: cleanModelLabel(reqStr(hwdRaw, "model", hwdPath)),
    scope: reqStr(hwdRaw, "scope", hwdPath),
    policy: reqStr(hwdRaw, "policy", hwdPath),
    budgetS: reqNum(hwdRaw, "budget_s", hwdPath),
    sitesPassed: reqNum(hwdRaw, "sites_passed", hwdPath),
    sitesRun: reqNum(hwdRaw, "sites_run", hwdPath),
    modelCallsTotal: reqNum(hwdRaw, "model_calls_total", hwdPath),
    usdTotal: reqNum(hwdRaw, "usd_total", hwdPath),
    totalWallS: reqNum(hwdRaw, "total_wall_s", hwdPath),
    medianWallS: reqNum(hwdRaw, "median_wall_s", hwdPath),
    tvRepairCalls,
    tvRepairWallS,
    rows: hwdRows,
    caveats: reqStrArr(hwdRaw, "caveats", hwdPath),
  };

  // Wrong answer history
  const wah = reqObj(root, "wrong_answer_history", "root");
  const wahMongo = reqObj(wah, "mongodb_answer_span", "wrong_answer_history");
  const wahShared = reqObj(wah, "shared_script_patch_bug", "wrong_answer_history");
  const wahEso = reqObj(wah, "eso_false_accept", "wrong_answer_history");

  const mongoRows = reqNum(wahMongo, "rows", "wrong_answer_history.mongodb_answer_span");
  const sharedRows = reqNum(wahShared, "rows", "wrong_answer_history.shared_script_patch_bug");
  const esoRows = reqNum(wahEso, "rows", "wrong_answer_history.eso_false_accept");

  // Provenance files (real files/commits only) and Related PRs
  const provenance = extractProvenance(root);

  // PR status
  const prStatus = reqObj(root, "pr_status", "root");
  const openDraftPrs = reqArr(prStatus, "open_draft", "pr_status").map((n) => `#${n}`);
  const mergedPrs = reqArr(prStatus, "merged_to_main", "pr_status").map((n) => `#${n}`);
  const prAsOf = reqStr(prStatus, "as_of", "pr_status");
  const openDraftNote = reqStr(prStatus, "open_draft_note", "pr_status");

  const matchedWolframAtlasS = reqNum(beMatched, "atlas_median_s", "breakeven.matched_wolfram");
  const matchedWolframBaselineS = reqNum(
    beMatched,
    "baseline_median_s",
    "breakeven.matched_wolfram"
  );
  const wolframSpeedup = formatMultiplier(
    reqStr(beMatched, "speedup", "breakeven.matched_wolfram")
  );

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
      replayBestMedianS: replayConfigs[replayConfigs.length - 1].medianS,
      replayBestP90S: replayConfigs[replayConfigs.length - 1].p90S,
      replayRows: reqNum(replayBench, "rows", "head_to_head.replay_bench"),
      h6WarmZeroCallMedianS: heldout6.warmZeroCallMedianS,
      demo5Usd: reqNum(demo5, "usd", "mapping.demo5"),
      demo5ModelCalls: reqNum(demo5, "model_calls", "mapping.demo5"),
      demo5Pages: reqNum(demo5, "pages", "mapping.demo5"),
      demo5Sites: reqNum(demo5, "sites", "mapping.demo5"),
      demo5WallMin: reqNum(demo5, "wall_min", "mapping.demo5"),
      wolframAtlasMedianS: matchedWolframAtlasS,
      wolframBaselineMedianS: matchedWolframBaselineS,
      wolframNTasks: reqNum(beMatched, "n_tasks", "breakeven.matched_wolfram"),
      wolframBothCorrect: reqStr(beMatched, "both_correct", "breakeven.matched_wolfram"),
      wolframSpeedup,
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
      prebuiltMappingUsd: reqNum(dev3Hist, "usd", "mapping.history.dev3_model_assisted_mapping"),
      prebuiltMappingMinutes: reqNum(
        dev3Hist,
        "minutes",
        "mapping.history.dev3_model_assisted_mapping"
      ),
      prebuiltMappingSites: reqNum(
        dev3Hist,
        "sites",
        "mapping.history.dev3_model_assisted_mapping"
      ),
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
    mapping: {
      crawlBudgetS,
      crawlBudgetPr,
      date: cleanDateLabel(reqStr(demo5, "date", "mapping.demo5")),
      sites: reqNum(demo5, "sites", "mapping.demo5"),
      sitesMappedOk: reqNum(demo5, "sites_mapped_ok", "mapping.demo5"),
      pages: reqNum(demo5, "pages", "mapping.demo5"),
      modelCalls: reqNum(demo5, "model_calls", "mapping.demo5"),
      usd: reqNum(demo5, "usd", "mapping.demo5"),
      wallS: reqNum(demo5, "wall_s", "mapping.demo5"),
      wallMin: reqNum(demo5, "wall_min", "mapping.demo5"),
      caveat: demo5CaveatClean,
      firstContactSummary: reqStr(mapping, "heldout5_first_contact", "mapping"),
      perSite,
    },
    replayBench: {
      rows: reqNum(replayBench, "rows", "head_to_head.replay_bench"),
      modelCalls: reqNum(replayBench, "model_calls", "head_to_head.replay_bench"),
      configs: replayConfigs,
    },
    liveDemo,
    agentComparison,
    hybridWarmDemo,
    breakeven: {
      title: reqStr(be, "title", "breakeven"),
      capUsd,
      wolframTotalRows,
      firstContactS: reqNum(beCurve, "first_contact_s", "breakeven.curve_for_chart"),
      perTaskAtlasS: reqNum(beCurve, "per_task_s_atlas", "breakeven.curve_for_chart"),
      perTaskAtlasBasis: reqStr(beCurve, "per_task_s_atlas_basis", "breakeven.curve_for_chart"),
      perTaskBaselineS: reqNum(beCurve, "per_task_s_baseline", "breakeven.curve_for_chart"),
      perTaskBaselineBasis: reqStr(
        beCurve,
        "per_task_s_baseline_basis",
        "breakeven.curve_for_chart"
      ),
      timeCrossingTask: reqNum(beCurve, "time_crossing_task", "breakeven.curve_for_chart"),
      costCrossingTask: reqNum(beCurve, "cost_crossing_task", "breakeven.curve_for_chart"),
      altNote: beAltClean,
      label: reqStr(beCurve, "label", "breakeven.curve_for_chart"),
      matchedWolfram: {
        nTasks: reqNum(beMatched, "n_tasks", "breakeven.matched_wolfram"),
        atlasMedianS: matchedWolframAtlasS,
        baselineMedianS: matchedWolframBaselineS,
        bothCorrect: reqStr(beMatched, "both_correct", "breakeven.matched_wolfram"),
        speedup: wolframSpeedup,
      },
      baselineAll3Sites: {
        n: reqNum(beBaseAll, "n", "breakeven.baseline_all_3_sites"),
        pass: reqNum(beBaseAll, "pass", "breakeven.baseline_all_3_sites"),
        wrong: reqNum(beBaseAll, "wrong", "breakeven.baseline_all_3_sites"),
      },
    },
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
    wrongAnswerHistory: {
      totalBeforeFixes: mongoRows + sharedRows + esoRows,
      mongodbRows: mongoRows,
      sharedScriptPatchRows: sharedRows,
      esoFalseAcceptRows: esoRows,
    },
    draftPrList: openDraftPrs,
    mergedPrList: mergedPrs,
    openDraftNote,
    prAsOf,
    provenanceFiles: provenance.files,
    relatedPrs: provenance.prs,
  };
}

export const stats: AtlasStats = loadStats();
