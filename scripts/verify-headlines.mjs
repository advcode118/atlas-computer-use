#!/usr/bin/env node
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";

const stats = JSON.parse(readFileSync(new URL("../data/stats.json", import.meta.url)));
const head = stats.head_to_head;
const homeUrl = process.argv[2] || "http://localhost:3123/";
async function readPage(url) {
  const response = await fetch(url);
  assert.ok(response.ok, `GET ${url} returned ${response.status}`);
  return (await response.text()).replace(/<script[\s\S]*?<\/script>/gi, "");
}
const html = await readPage(homeUrl);
const text = (markup) => markup
  .replace(/<!--.*?-->/g, "")
  .replace(/<[^>]*>/g, " ")
  .replace(/\s+/g, " ")
  .trim();
const armIds = ["browser_use", "atlas_first", "atlas_reworded", "atlas_new_value", "atlas_repeat"];
const seconds = (n, places = 1) => `${n.toFixed(places)} s`;
const [browserArm, firstArm] = head.denominator_40.arms;
const breakEven = head.break_even;

for (const [i, arm] of head.denominator_40.arms.entries()) {
  const row = html.match(new RegExp(`<tr[^>]*data-benchmark-arm="${armIds[i]}"[^>]*>(.*?)</tr>`, "s"));
  assert.ok(row, `Missing table row for ${arm.arm}`);
  const cells = [...row[1].matchAll(/<td[^>]*>(.*?)<\/td>/gs)].map((cell) => text(cell[1]));
  assert.deepEqual(cells.slice(1), [
    `${arm.pass}/${arm.n}`, String(arm.wrong), seconds(arm.median_s), seconds(arm.mean_s),
    seconds(arm.p90_s), `$${arm.usd_per_task.toFixed(4)}`, arm.calls_per_task?.toFixed(2) ?? "—",
  ], arm.arm);
}

for (const config of head.replay_bench.configs) {
  const card = html.match(new RegExp(`<li[^>]*data-replay-config="${config.id}"[^>]*>(.*?)</li>`, "s"));
  assert.ok(card, `Missing replay card for ${config.config}`);
  for (const claim of [
    config.config,
    seconds(config.median_s, 2),
    `Mean ${seconds(config.mean_s, 2)} · p90 ${seconds(config.p90_s, 2)}`,
    `${config.pass} completed replays passed · ${config.needs_model} needed a model`,
  ]) assert.ok(text(card[1]).includes(claim), `${config.id}: ${claim}`);
}

const page = text(html);
for (const claim of [
  `${head.derived.repeat_vs_browser_use_median_speedup} faster`,
  `${head.derived.repeat_vs_browser_use_cost_ratio} cheaper`,
  `vs browser-use ${seconds(browserArm.median_s)}; mean API cost $${firstArm.usd_per_task.toFixed(4)} vs $${browserArm.usd_per_task.toFixed(4)}`,
  "Exact repeats only, after a first write on a pre-mapped site",
  `${breakEven?.model_built_maps?.visits} visits`,
  `${breakEven?.zero_cost_automaps?.visits} visits`,
  "historical model-built maps",
  "$0 code-only automaps",
  "visits = ceil((amortized map cost per task + Atlas first-write cost - Atlas exact-repeat cost) / (browser-use cost - Atlas exact-repeat cost))",
  "tuned benchmark with pre-built maps",
  "no claim here about accuracy on unseen sites",
]) assert.ok(page.includes(claim), `Missing claim or qualifier: ${claim}`);
assert.doesNotMatch(page, /Grok Bot|heldout[56]|wrong answer texts/);
for (const href of [...html.matchAll(/href="#([^"]+)"/g)]) {
  assert.ok(html.includes(`id="${href[1]}"`), `Missing anchor: ${href[1]}`);
}
const evidenceSources = new Set([
  ...Object.values(head.sources),
  head.replay_bench.source,
  ...Object.values(head.break_even?.sources ?? {}),
]);
for (const source of evidenceSources) {
  assert.ok(html.includes(`/blob/${stats.evidence_commit}/${source}`), `Missing evidence link: ${source}`);
}

const [clock, runs, desktop] = await Promise.all(
  ["/clock", "/runs", "/desktop"].map((path) => readPage(new URL(path, homeUrl))),
);
assert.match(clock, /id="clock"/, "/clock must render the interactive clock");
for (const [path, markup] of [["/", html], ["/runs", runs], ["/desktop", desktop]]) {
  assert.match(markup, /<a[^>]*href="\/clock"[^>]*>\s*Clock\s*<\/a>/, `${path} must link to the clock`);
}
assert.match(html, /<a[^>]*href="\/runs"[^>]*>\s*Measured Runs\s*<\/a>/, "/ must link to Measured Runs");
console.log("Published benchmarks, evidence links and legacy navigation verified.");
