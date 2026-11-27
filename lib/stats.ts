import rawStats from "@/data/stats.json";

const head = rawStats.head_to_head;
const armMeta = [
  { id: "browser_use", label: "browser-use", phaseNote: "runs fresh every visit", encoding: "baseline" },
  { id: "atlas_first", label: "First write", phaseNote: "writes & verifies a script", encoding: "first" },
  { id: "atlas_reworded", label: "Reworded question", phaseNote: "can adapt a saved script", encoding: "adapt" },
  { id: "atlas_new_value", label: "Same question, new value", phaseNote: "can reuse script shape", encoding: "adapt" },
  { id: "atlas_repeat", label: "Exact repeat", phaseNote: "can replay a saved script", encoding: "repeat" },
] as const;
const arms = armMeta.map(({ id, label, phaseNote, encoding }, i) => {
  const arm = head.denominator_40.arms[i];
  return {
    id,
    plainLabel: label,
    shortLabel: label,
    phaseNote,
    encoding,
    pass: arm.pass,
    n: arm.n,
    wrong: arm.wrong,
    medianS: arm.median_s,
    meanS: arm.mean_s,
    p90S: arm.p90_s,
    usdPerTask: arm.usd_per_task,
    callsPerTask: arm.calls_per_task,
    zeroCallRows: arm.zero_call_rows,
  };
});

const [browserUse, firstVisit, , , repeat] = arms;
const repeatVsBuSpeedup = head.derived.repeat_vs_browser_use_median_speedup;
const repeatVsBuCostRatio = head.derived.repeat_vs_browser_use_cost_ratio;
const repeatScope = head.derived.repeat_scope;
const nightlyReplayTasks = rawStats.architecture.nightly_replay_tasks;

export const stats = {
  schema: rawStats.schema,
  evidenceCommit: rawStats.evidence_commit,
  hero: {
    firstVisit,
    browserUse,
    repeat,
    repeatMedianS: repeat.medianS,
    repeatVsBuSpeedup,
    repeatVsBuCostRatio,
    repeatScope,
    dev3N: browserUse.n,
    dev3Sites: head.sites,
    dev3Model: head.model,
  },
  headToHead: {
    date: head.date,
    model: head.model,
    dev3Sites: head.sites,
    arms,
    denom38Arms: [head.denominator_38.browser_use, head.denominator_38.atlas_first, head.denominator_38.atlas_repeat],
    repeatVsBrowserUseSpeedup: repeatVsBuSpeedup,
    repeatVsBrowserUseCostRatio: repeatVsBuCostRatio,
    repeatScope,
    breakEven: head.break_even,
  },
  replay: head.replay_bench,
  architecture: {
    roadmapNotBuilt: rawStats.architecture.roadmap_not_built,
    nightlyReplayBadge: `Nightly replay · ${nightlyReplayTasks} tasks`,
    nightlyReplayTasks,
  },
  provenanceFiles: [
    ...Object.values(head.sources),
    head.replay_bench.source,
    head.replay_bench.summary,
    ...Object.values(head.break_even.sources),
    rawStats.architecture.replay_library,
    rawStats.architecture.workflow,
  ],
};

export type AtlasStats = typeof stats;
export type HeadToHeadArm = (typeof arms)[number];
