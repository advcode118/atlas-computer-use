import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import test from "node:test";

const read = (file) => readFileSync(new URL(`../${file}`, import.meta.url), "utf8");
const rows = (name) => read(`atlas/eval/results/${name}.jsonl`).trim().split("\n").map((line) => JSON.parse(line));
const stats = JSON.parse(read("data/stats.json"));
const { head_to_head: head } = stats;
const browser = rows("browser_use_sol_dev3_20261121").filter((row) => row.arm === "browser_use");
const atlas = rows("dev3_shape_gpt-6.1-sol_full_fixed");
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
