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
function extractScenarioCard(markup, scenarioId) {
  const startRe = new RegExp(`<div\\b[^>]*data-break-even-scenario="${scenarioId}"[^>]*>`, "i");
  const startMatch = startRe.exec(markup);
  assert.ok(startMatch, `Missing break-even card for ${scenarioId}`);
  const tagRe = /<div\b[^>]*>|<\/div>/gi;
  tagRe.lastIndex = startMatch.index;
  let depth = 0;
  let match;
  while ((match = tagRe.exec(markup)) !== null) {
    if (match[0].startsWith("</")) depth -= 1;
    else if (!match[0].endsWith("/>")) depth += 1;
    if (depth === 0) return markup.slice(startMatch.index, tagRe.lastIndex);
  }
  assert.fail(`Unclosed break-even card for ${scenarioId}`);
}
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

const historicalScenario = breakEven.model_built_maps;
const allRecordedScenario = breakEven.all_recorded_map_attempts;
const zeroCostScenario = breakEven.zero_cost_automaps;
const breakEvenScenarios = [historicalScenario, zeroCostScenario];
const scenarioCards = Object.fromEntries(
  breakEvenScenarios.map((scenario) => [scenario.id, text(extractScenarioCard(html, scenario.id))]),
);
for (const scenario of breakEvenScenarios) {
  assert.ok(
    scenarioCards[scenario.id].includes(`${scenario.visits_per_task} visits per task`),
    `${scenario.id}: expected ${scenario.visits_per_task} visits per task inside its own card`,
  );
}
const historicalCard = scenarioCards[historicalScenario.id];
assert.ok(historicalCard.includes(historicalScenario.label), "historical card must use the one-build-per-site label");
assert.ok(
  historicalCard.includes(`$${historicalScenario.map_cost_total_usd.toFixed(4)}`),
  "historical card must show the latest-completed-map total",
);
assert.ok(historicalCard.includes("all recorded rebuild attempts"), "historical card must disclose all recorded rebuild attempts");
assert.ok(historicalCard.includes("dev3_maps.jsonl"), "historical card must name dev3_maps.jsonl for the all-attempts disclosure");
assert.ok(
  historicalCard.includes(`$${allRecordedScenario.map_cost_total_usd.toFixed(4)}`),
  "historical card must show the all-recorded-attempts total",
);
assert.ok(
  historicalCard.includes(`${allRecordedScenario.visits_per_task} visits per task`),
  "historical card must show the all-recorded-attempts break-even",
);
const zeroCostCard = scenarioCards[zeroCostScenario.id];
assert.ok(zeroCostCard.includes(zeroCostScenario.label), "zero-cost card must use the projection label");
assert.ok(
  zeroCostCard.toLowerCase().includes("projection assuming unchanged solve costs"),
  "zero-cost card must disclose the unchanged-solve-cost projection assumption",
);

const page = text(html);
for (const claim of [
  `${head.derived.repeat_vs_browser_use_median_speedup} faster`,
  `${head.derived.repeat_vs_browser_use_cost_ratio} cheaper`,
  `vs browser-use ${seconds(browserArm.median_s)}; mean API cost $${firstArm.usd_per_task.toFixed(4)} vs $${browserArm.usd_per_task.toFixed(4)}`,
  "Exact repeats only, after a first write on a pre-mapped site",
  "one-build-per-site historical estimate",
  "$0 code-only automap projection",
  "visits per task = ceil((amortized map cost per task + Atlas first-write cost - Atlas exact-repeat cost) / (browser-use cost - Atlas exact-repeat cost))",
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
