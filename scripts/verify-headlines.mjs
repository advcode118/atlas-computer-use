#!/usr/bin/env node
/**
 * verify-headlines.mjs: checks that the Bench 60 homepage's headline claims
 * match data/bench60.json. Each expected string is recomputed from the raw
 * per-task results here, independently of the page code.
 */
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";

const data = JSON.parse(readFileSync(new URL("../data/bench60.json", import.meta.url)));
const homeUrl = process.argv[2] || "http://localhost:3123/";

const response = await fetch(homeUrl);
assert.ok(response.ok, `GET ${homeUrl} returned ${response.status}`);
const page = (await response.text())
  .replace(/<script[\s\S]*?<\/script>/gi, "")
  .replace(/<!--.*?-->/g, "")
  .replace(/<[^>]*>/g, " ")
  .replace(/&#x27;|&#39;/g, "'")
  .replace(/&amp;/g, "&")
  .replace(/\s+/g, " ");

const tasks = data.categories.flatMap((c) => c.tasks);
const median = (xs) => {
  const s = [...xs].sort((a, b) => a - b);
  const m = Math.floor(s.length / 2);
  return s.length % 2 ? s[m] : (s[m - 1] + s[m]) / 2;
};
const fmtS = (s) => (s < 10 ? `${s.toFixed(2)}s` : `${s.toFixed(1)}s`);
const med = (ts, arm) => median(ts.map((t) => t.results[arm].wall_s));
const solved = (ts, arm) => ts.filter((t) => t.results[arm].passed).length;

const claims = [];

// Atlas (track 1): repeat speed-up and solve counts.
const atlas = tasks.filter((t) => t.track === 1);
// Whole-track medians come from the published scope summary (unrounded run times);
// they must agree with the rounded per-task times to within rounding.
const aw = data.scopes.atlas_t1.atlas_warm.med_s;
const ab = data.scopes.atlas_t1.browser_use.med_s;
assert.ok(Math.abs(aw - med(atlas, "atlas_warm")) < 0.01 && Math.abs(ab - med(atlas, "browser_use")) < 0.01, "scope medians disagree with per-task results");
claims.push(`${(ab / aw).toFixed(1)}× faster than Browser-Use when a task is repeated (median ${fmtS(aw)} vs ${fmtS(ab)})`);
claims.push(
  `Solved ${solved(atlas, "atlas_warm")} of ${atlas.length} on repeat (Browser-Use ${solved(atlas, "browser_use")}, Playwright MCP ${solved(atlas, "playwright_mcp")})`,
);

// Compass (track 2): saved-plan and re-checked-live cases against Browser-Use.
const compass = tasks.filter((t) => t.track === 2);
const saved = compass.filter((t) => t.results.atlas_warm.usd === 0);
const live = compass.filter((t) => t.results.atlas_warm.usd > 0);
const [ss, sb] = [med(saved, "atlas_warm"), med(saved, "browser_use")];
const [ls, lb] = [med(live, "atlas_warm"), med(live, "browser_use")];
assert.ok(ss < sb && ls > lb, "Compass saved-plan should be faster and re-checked-live slower; update the page copy");
claims.push(`Saved plan · ${saved.length} tasks ${fmtS(ss)} ${(sb / ss).toFixed(0)}× faster than Browser-Use (${fmtS(sb)})`);
claims.push(`${solved(saved, "atlas_warm")}/${saved.length} solved`);
claims.push(`Re-checked live · ${live.length} tasks ${fmtS(ls)} ▼ ${(ls / lb).toFixed(1)}× slower than Browser-Use (${fmtS(lb)})`);
claims.push(`${solved(live, "atlas_warm")}/${live.length} solved`);

// "No wrong answer claimed as finished" is only allowed if no arm has a false accept.
const falseAccepts = tasks.flatMap((t) => Object.values(t.results)).filter((r) => r.fa).length;
if (page.includes("ever claimed a wrong answer as finished")) {
  assert.equal(falseAccepts, 0, "Page says no wrong answers were claimed, but bench60.json has false accepts");
}
claims.push(`${data.total_jobs} runs in total`);

for (const claim of claims) assert.ok(page.includes(claim), `Homepage is missing headline claim: "${claim}"`);
console.log(`PASS: ${claims.length} Bench 60 headline claims match data/bench60.json (${falseAccepts} false accepts)`);
