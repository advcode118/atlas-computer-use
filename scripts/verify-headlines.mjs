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
function locateScenarioCard(markup, scenarioId) {
  const marker = `data-break-even-scenario="${scenarioId}"`;
  const markerIndex = markup.indexOf(marker);
  assert.notEqual(markerIndex, -1, `Missing break-even card for ${scenarioId}`);
  const start = markup.lastIndexOf("<div", markerIndex);
  assert.notEqual(start, -1, `Missing opening div for ${scenarioId}`);
  const tagRe = /<div\b[^>]*>|<\/div>/gi;
  tagRe.lastIndex = start;
  let depth = 0;
  let match;
  while ((match = tagRe.exec(markup)) !== null) {
    if (match[0].startsWith("</")) depth -= 1;
    else if (!match[0].endsWith("/>")) depth += 1;
    if (depth === 0) {
      return {
        start,
        end: tagRe.lastIndex,
        html: markup.slice(start, tagRe.lastIndex),
      };
    }
  }
  assert.fail(`Unclosed break-even card for ${scenarioId}`);
}
function extractScenarioCard(markup, scenarioId) {
  return locateScenarioCard(markup, scenarioId).html;
}
function hasAttribute(openTag, attrName) {
  const tag = openTag.toLowerCase();
  const attr = attrName.toLowerCase();
  return [` ${attr}=`, ` ${attr} `, ` ${attr}>`, ` ${attr}/>`].some((pattern) => tag.includes(pattern));
}
function locateMarkedElement(markup, attrName) {
  const openTagRe = /<([a-z][\w-]*)\b[^>]*>/gi;
  const matches = [];
  for (const openTag of markup.matchAll(openTagRe)) {
    if (!hasAttribute(openTag[0], attrName)) continue;
    const openEnd = openTag.index + openTag[0].length;
    const closeTag = `</${openTag[1].toLowerCase()}>`;
    const contentEnd = markup.toLowerCase().indexOf(closeTag, openEnd);
    assert.notEqual(contentEnd, -1, `Unclosed ${attrName} element`);
    matches.push({ openEnd, contentEnd });
  }
  assert.equal(matches.length, 1, `Expected exactly one ${attrName} element`);
  return matches[0];
}
function extractMarkedElementText(markup, attrName) {
  const element = locateMarkedElement(markup, attrName);
  return text(markup.slice(element.openEnd, element.contentEnd));
}
function replaceMarkedElementText(markup, scenarioId, attrName, replacement) {
  const card = locateScenarioCard(markup, scenarioId);
  const element = locateMarkedElement(card.html, attrName);
  const mutatedCard = card.html.slice(0, element.openEnd) + replacement + card.html.slice(element.contentEnd);
  return markup.slice(0, card.start) + mutatedCard + markup.slice(card.end);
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
const usd = (n) => `$${n.toFixed(4)}`;
const kpiText = (scenario) => `${scenario.visits_per_task} visits per task`;
const allAttemptsDisclosure = `Counting all recorded rebuild attempts in dev3_maps.jsonl (${usd(allRecordedScenario.map_cost_total_usd)}): ${allRecordedScenario.visits_per_task} visits per task.`;

function verifyBreakEvenCards(markup) {
  const rawCards = Object.fromEntries(
    breakEvenScenarios.map((scenario) => [scenario.id, extractScenarioCard(markup, scenario.id)]),
  );
  const cards = Object.fromEntries(
    breakEvenScenarios.map((scenario) => [scenario.id, text(rawCards[scenario.id])]),
  );
  for (const scenario of breakEvenScenarios) {
    assert.equal(
      extractMarkedElementText(rawCards[scenario.id], "data-break-even-kpi"),
      kpiText(scenario),
      `${scenario.id}: KPI must exactly equal its own break-even value`,
    );
  }
  assert.equal(
    extractMarkedElementText(rawCards[historicalScenario.id], "data-break-even-all-attempts"),
    allAttemptsDisclosure,
    "all-attempts disclosure must exactly bind the total cost and break-even count",
  );
  return cards;
}

function expectBreakEvenFailure(mutatedHtml, description) {
  let failure;
  try {
    verifyBreakEvenCards(mutatedHtml);
  } catch (error) {
    failure = error;
  }
  assert.ok(failure, `Negative check unexpectedly passed: ${description}`);
  console.log(`Negative check passed: ${description}`);
}

const scenarioCards = verifyBreakEvenCards(html);
const historicalKpi = kpiText(historicalScenario);
const allRecordedKpi = `${allRecordedScenario.visits_per_task} visits per task`;
const zeroCostKpi = kpiText(zeroCostScenario);

expectBreakEvenFailure(
  replaceMarkedElementText(html, zeroCostScenario.id, "data-break-even-kpi", allRecordedKpi),
  `changing the zero-cost KPI from ${zeroCostKpi} to ${allRecordedKpi}`,
);

const swappedAllAttemptsDisclosure = allAttemptsDisclosure.replace(
  `${allRecordedScenario.visits_per_task} visits per task`,
  `${historicalScenario.visits_per_task} visits per task`,
);
let swappedHistorical = replaceMarkedElementText(
  html,
  historicalScenario.id,
  "data-break-even-kpi",
  allRecordedKpi,
);
swappedHistorical = replaceMarkedElementText(
  swappedHistorical,
  historicalScenario.id,
  "data-break-even-all-attempts",
  swappedAllAttemptsDisclosure,
);
expectBreakEvenFailure(
  swappedHistorical,
  `swapping ${historicalKpi} and ${allRecordedKpi} within the historical card`,
);

let swappedAcrossCards = replaceMarkedElementText(
  html,
  historicalScenario.id,
  "data-break-even-kpi",
  zeroCostKpi,
);
swappedAcrossCards = replaceMarkedElementText(
  swappedAcrossCards,
  zeroCostScenario.id,
  "data-break-even-kpi",
  historicalKpi,
);
expectBreakEvenFailure(
  swappedAcrossCards,
  `swapping ${historicalKpi} and ${zeroCostKpi} between cards`,
);

const historicalCard = scenarioCards[historicalScenario.id];
assert.ok(historicalCard.includes(historicalScenario.label), "historical card must use the one-build-per-site label");
assert.ok(
  historicalCard.includes(usd(historicalScenario.map_cost_total_usd)),
  "historical card must show the latest-completed-map total",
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
