/**
 * bench60-derived.mjs: every number the Bench 60 page can show, derived from
 * data/bench60.json with the same maths as app/benchmarks/ProductSplit.tsx.
 *
 * verify-stats.mjs adds these to its allowed set, so a number on the rendered
 * page passes only if it comes from bench60.json directly or from one of these
 * documented derivations:
 *   - per-subset summaries (median, mean, p90, cost per task and per 1,000
 *     tasks, solved counts) for each arm, where a subset is a product track,
 *     a task type within a track, or Compass's saved-plan / re-checked-live split;
 *   - time ratios between two arms on the same subset (the "N× faster" labels).
 */

const ARMS = ["atlas_warm", "atlas_cold", "browser_use", "playwright_mcp"];

function median(xs) {
  if (!xs.length) return 0;
  const s = [...xs].sort((a, b) => a - b);
  const m = Math.floor(s.length / 2);
  return s.length % 2 ? s[m] : (s[m - 1] + s[m]) / 2;
}

function summarize(tasks, arm) {
  const rs = tasks.map((t) => t.results[arm]).filter(Boolean);
  const walls = rs.map((r) => r.wall_s);
  const sorted = [...walls].sort((a, b) => a - b);
  const usd = rs.reduce((s, r) => s + r.usd, 0);
  return {
    n: rs.length,
    passed: rs.filter((r) => r.passed).length,
    med_s: median(walls),
    mean_s: walls.reduce((s, w) => s + w, 0) / Math.max(1, walls.length),
    p90_s: sorted.length ? sorted[Math.max(0, Math.ceil(0.9 * sorted.length) - 1)] : 0,
    usd_per_task: usd / Math.max(1, rs.length),
    zero_cost_hits: rs.filter((r) => r.usd === 0).length,
  };
}

/** Returns the derived numbers; the caller formats them (toFixed 0..4). */
export function bench60DerivedNumbers(data) {
  const out = [];
  const subsets = [];
  const tasks = data.categories.flatMap((c) => c.tasks);
  for (const track of [1, 2]) {
    const inTrack = tasks.filter((t) => t.track === track);
    subsets.push(inTrack);
    for (const c of data.categories) subsets.push(c.tasks.filter((t) => t.track === track));
    if (track === 2) {
      subsets.push(inTrack.filter((t) => t.results.atlas_warm.usd === 0));
      subsets.push(inTrack.filter((t) => t.results.atlas_warm.usd > 0));
    }
  }

  const summaries = [];
  for (const sub of subsets.filter((s) => s.length)) {
    const byArm = Object.fromEntries(ARMS.map((a) => [a, summarize(sub, a)]));
    summaries.push(byArm);
  }
  // The published scope summaries are compared against each other too.
  for (const scope of Object.values(data.scopes)) summaries.push(scope);
  if (data.compass_cached_plan_warm) summaries.push({ atlas_warm: data.compass_cached_plan_warm });

  for (const byArm of summaries) {
    for (const s of Object.values(byArm)) {
      out.push(s.n, s.passed, s.med_s, s.mean_s, s.p90_s, s.usd_per_task, s.usd_per_task * 1000, s.zero_cost_hits);
    }
    for (const a of Object.values(byArm)) {
      for (const b of Object.values(byArm)) {
        if (a !== b && a.med_s > 0 && b.med_s > 0) out.push(a.med_s / b.med_s);
      }
    }
  }
  return out.filter(Number.isFinite);
}
