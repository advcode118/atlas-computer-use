import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import test from "node:test";

const read = (file) => readFileSync(new URL(`../${file}`, import.meta.url), "utf8");
const rows = (name) => read(`atlas/eval/results/${name}.jsonl`).trim().split("\n").map((line) => JSON.parse(line));
const stats = JSON.parse(read("data/stats.json"));
const { head_to_head: head } = stats;
const browser = rows("browser_use_sol_dev3_20261121").filter((row) => row.arm === "browser_use");
const atlas = rows("dev3_shape_gpt-6.1-sol_full_fixed");
const mapRows = rows("dev3_maps");
const zeroCostMapRows = rows("nollm_maps");
const phases = Array.from("ABCD", (phase) => atlas.filter((row) => row.phase === phase));
const mean = (values) => values.reduce((sum, n) => sum + n, 0) / values.length;
const round = (n, places) => Number(n.toFixed(places));

function times(values) {
  const sorted = [...values].sort((a, b) => a - b);
  const mid = (sorted.length - 1) / 2;
  return {
    median: (sorted[Math.floor(mid)] + sorted[Math.ceil(mid)]) / 2,
    mean: mean(sorted),
    p90: sorted[Math.round(0.9 * (sorted.length - 1))],
  };
}

function metrics(run, baseline = false) {
  const latency = times(run.map((r) => baseline ? r.wall_ms / 1000 : r.latency_s));
  return {
    pass: run.filter((r) => baseline ? r.success === true : r.correct === true).length,
    n: run.length,
    wrong: baseline ? undefined : run.filter((r) => r.false_accept === true).length,
    median_s: round(latency.median, 1),
    mean_s: round(latency.mean, 1),
    p90_s: round(latency.p90, 1),
    usd_per_task: round(mean(run.map((r) => r.usd)), 4),
  };
}

test("dev3 result counts, timing, and prices match the committed rows", () => {
  const [first, , , repeat] = phases;
  assert.deepEqual(browser.map((r) => r.task_id).sort(), first.map((r) => r.task_id).sort());
  assert.deepEqual(first.map((r) => r.task_id).sort(), repeat.map((r) => r.base_id).sort());
  assert.equal(new Set(first.map((r) => r.site)).size, head.sites);
  for (const [index, run] of [browser, ...phases].entries()) {
    const arm = head.denominator_40.arms[index];
    for (const [key, value] of Object.entries(metrics(run, index === 0))) {
      if (value !== undefined) assert.equal(arm[key], value, `${arm.arm}: ${key}`);
    }
    if (index !== 0) {
      assert.equal(arm.calls_per_task, round(mean(run.map((r) => r.llm_calls)), 2), arm.arm);
    }
  }
  assert.equal(head.denominator_40.arms[4].zero_call_rows, repeat.filter((r) => r.llm_calls === 0).length);
});

test("the site-up comparison excludes the same logged outages for both arms", () => {
  const [first, , , repeat] = phases;
  const outages = new Set(first.filter((r) => r.external?.startsWith("site_down:")).map((r) => r.task_id));
  for (const [name, run] of Object.entries({ browser_use: browser, atlas_first: first, atlas_repeat: repeat })) {
    const eligible = run.filter((r) => !outages.has(r.base_id ?? r.task_id));
    const expected = metrics(eligible, name === "browser_use");
    for (const key of ["pass", "n"]) assert.equal(head.denominator_38[name][key], expected[key], name);
  }
});

test("headline ratios use unrounded measurements", () => {
  const [first, , , repeat] = phases;
  const repeatMedian = times(repeat.map((r) => r.latency_s)).median;
  const multiplier = (value) => Number.parseFloat(value);
  assert.equal(multiplier(head.derived.repeat_vs_first_write_median_speedup),
    round(times(first.map((r) => r.latency_s)).median / repeatMedian, 1));
  assert.equal(multiplier(head.derived.repeat_vs_browser_use_median_speedup),
    round(times(browser.map((r) => r.wall_ms / 1000)).median / repeatMedian, 1));
  assert.equal(multiplier(head.derived.repeat_vs_browser_use_cost_ratio),
    round(mean(browser.map((r) => r.usd)) / mean(repeat.map((r) => r.usd)), 1));
});

test("first-visit comparison and repeat scope are explicit", () => {
  const [first] = phases;
  const medianDelta = times(first.map((r) => r.latency_s)).median - times(browser.map((r) => r.wall_ms / 1000)).median;
  const costDelta = mean(first.map((r) => r.usd)) - mean(browser.map((r) => r.usd));
  assert.equal(head.derived.first_write_minus_browser_use_median_s, round(medianDelta, 6));
  assert.equal(head.derived.first_write_minus_browser_use_cost_usd, round(costDelta, 6));
  assert.equal(head.derived.repeat_scope, "per repeat, after a first write on a pre-mapped site");
});

test("API-cost break-even is derived from the committed rows", () => {
  const [first, , , repeat] = phases;
  const breakEven = head.break_even;
  assert.ok(breakEven, "head_to_head.break_even is missing");
  assert.equal(breakEven.task_count, first.length);
  const sites = [...new Set(first.map((r) => r.site))];
  assert.equal(breakEven.site_count, sites.length);

  const latestMaps = new Map();
  for (const row of mapRows) {
    if (!row.error) latestMaps.set(row.site, row);
  }
  assert.deepEqual(sites.filter((site) => !latestMaps.has(site)), []);
  const totalMapCost = sites.reduce((sum, site) => sum + (latestMaps.get(site).cost_usd ?? 0), 0);
  const allRecordedMapCost = mapRows.reduce((sum, row) => sum + (row.cost_usd ?? 0), 0);
  const amortizedMapCost = totalMapCost / first.length;
  const allRecordedAmortizedMapCost = allRecordedMapCost / first.length;
  const browserCost = mean(browser.map((r) => r.usd));
  const firstCost = mean(first.map((r) => r.usd));
  const repeatCost = mean(repeat.map((r) => r.usd));
  const savingsPerRepeat = browserCost - repeatCost;
  const unroundedVisits = (mapCost) => (mapCost + firstCost - repeatCost) / savingsPerRepeat;
  const visits = (mapCost) => Math.ceil(unroundedVisits(mapCost));

  assert.equal(breakEven.model_built_map_cost_total_usd, round(totalMapCost, 4));
  assert.equal(breakEven.model_built_map_cost_per_task_usd, round(amortizedMapCost, 6));
  assert.equal(breakEven.browser_use_cost_per_visit_usd, round(browserCost, 8));
  assert.equal(breakEven.atlas_first_write_cost_usd, round(firstCost, 8));
  assert.equal(breakEven.atlas_exact_repeat_cost_usd, round(repeatCost, 8));
  assert.equal(breakEven.repeat_savings_per_visit_usd, round(savingsPerRepeat, 8));

  const oneBuild = breakEven.model_built_maps;
  assert.equal(oneBuild.id, "model_built_maps");
  assert.equal(oneBuild.label, "one-build-per-site historical estimate");
  assert.equal(oneBuild.map_cost_total_usd, breakEven.model_built_map_cost_total_usd);
  assert.equal(oneBuild.map_cost_per_task_usd, breakEven.model_built_map_cost_per_task_usd);
  assert.equal(oneBuild.unrounded_visits_per_task, round(unroundedVisits(amortizedMapCost), 6));
  assert.equal(oneBuild.visits_per_task, visits(amortizedMapCost));

  const allRecorded = breakEven.all_recorded_map_attempts;
  assert.equal(allRecorded.label, "all recorded rebuild attempts");
  assert.equal(allRecorded.recorded_attempts, mapRows.length);
  assert.equal(allRecorded.recorded_attempts_with_cost, mapRows.filter((row) => typeof row.cost_usd === "number").length);
  assert.equal(allRecorded.recorded_error_attempts, mapRows.filter((row) => row.error).length);
  assert.equal(allRecorded.superseded_map_cost_total_usd, round(allRecordedMapCost - totalMapCost, 4));
  assert.equal(allRecorded.map_cost_total_usd, round(allRecordedMapCost, 4));
  assert.equal(allRecorded.map_cost_per_task_usd, round(allRecordedAmortizedMapCost, 6));
  assert.equal(allRecorded.unrounded_visits_per_task, round(unroundedVisits(allRecordedAmortizedMapCost), 6));
  assert.equal(allRecorded.visits_per_task, visits(allRecordedAmortizedMapCost));

  const zeroCost = breakEven.zero_cost_automaps;
  assert.equal(zeroCost.id, "zero_cost_automaps");
  assert.equal(zeroCost.label, "$0 code-only automap projection");
  assert.equal(zeroCost.map_cost_total_usd, 0);
  assert.equal(zeroCost.map_cost_per_task_usd, 0);
  assert.equal(zeroCost.unrounded_visits_per_task, round(unroundedVisits(0), 6));
  assert.equal(zeroCost.visits_per_task, visits(0));

  const atlasCostThrough = (mapCost, visitCount) => mapCost + firstCost + repeatCost * (visitCount - 1);
  for (const [mapCost, scenario] of [
    [amortizedMapCost, oneBuild],
    [allRecordedAmortizedMapCost, allRecorded],
    [0, zeroCost],
  ]) {
    assert.ok(atlasCostThrough(mapCost, scenario.visits_per_task) <= browserCost * scenario.visits_per_task);
    assert.ok(atlasCostThrough(mapCost, scenario.visits_per_task - 1) > browserCost * (scenario.visits_per_task - 1));
  }
  assert.equal(
    breakEven.formula,
    "visits per task = ceil((amortized map cost per task + Atlas first-write cost - Atlas exact-repeat cost) / (browser-use cost - Atlas exact-repeat cost)); the first write is visit 1",
  );
  assert.equal(breakEven.sources.model_built_maps, "atlas/eval/results/dev3_maps.jsonl");
  assert.equal(breakEven.sources.zero_cost_automaps, "atlas/eval/results/nollm_maps.jsonl");
  assert.equal(breakEven.sources.zero_cost_summary, "atlas/eval/results/nollm_experiment.md");
  assert.ok(zeroCostMapRows.length > 0);
  assert.ok(zeroCostMapRows.every((row) => row.cost_usd === 0));
});

test("zero-call replay discloses the rows needing a model in every configuration", () => {
  const replay = rows("replay_bench");
  const configs = head.replay_bench.configs;
  assert.deepEqual(configs.map((cfg) => cfg.id).sort(), [...new Set(replay.map((r) => r.cfg))].sort());
  for (const cfg of configs) {
    const all = replay.filter((r) => r.cfg === cfg.id);
    const completed = all.filter((r) => !r.needs_model);
    const latency = times(completed.map((r) => r.wall_s));
    assert.equal(cfg.pass, `${completed.filter((r) => r.correct === true).length}/${completed.length}`);
    assert.equal(cfg.needs_model, all.length - completed.length);
    assert.equal(cfg.http_rows, completed.filter((r) => r.path === "exact_http").length);
    for (const key of ["median", "mean", "p90"]) {
      assert.equal(cfg[`${key}_s`], round(latency[key], 2), `${cfg.id}: ${key}`);
    }
  }
});

test("published data does not contain comparisons without checked-in run rows", () => {
  for (const name of ["grokbot_comparison", "heldout", "live_demo_5site", "look_fallback"]) {
    assert.ok(!(name in stats), name);
  }
});

test("the nightly replay badge counts library tasks, not script shapes", () => {
  const replayLibrary = JSON.parse(read(stats.architecture.replay_library));
  assert.equal(stats.architecture.nightly_replay_tasks, replayLibrary.tasks.length);
});
