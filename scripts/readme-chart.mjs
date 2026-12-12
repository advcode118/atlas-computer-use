#!/usr/bin/env node
/**
 * readme-chart.mjs: draws the README's Bench 60 chart from data/bench60.json.
 *   node scripts/readme-chart.mjs   ->  .github/readme/bench60.svg
 * Every number in the SVG is computed here from the data file; nothing is typed in.
 */
import { readFileSync, writeFileSync } from "node:fs";

const data = JSON.parse(readFileSync(new URL("../data/bench60.json", import.meta.url)));
const tasks = data.categories.flatMap((c) => c.tasks);
const median = (xs) => {
  const s = [...xs].sort((a, b) => a - b);
  const m = Math.floor(s.length / 2);
  return s.length % 2 ? s[m] : (s[m - 1] + s[m]) / 2;
};
const sub = (ts, arm) => ({
  med: median(ts.map((t) => t.results[arm].wall_s)),
  passed: ts.filter((t) => t.results[arm].passed).length,
  n: ts.length,
});
const scope = (key, arm) => ({ med: data.scopes[key][arm].med_s, passed: data.scopes[key][arm].passed, n: data.scopes[key][arm].n });

const compassTasks = tasks.filter((t) => t.track === 2);
const saved = compassTasks.filter((t) => t.results.atlas_warm.usd === 0);
const live = compassTasks.filter((t) => t.results.atlas_warm.usd > 0);

const C = { atlas: "#e87a48", compass: "#6ee7b7", bu: "#a89f95", pw: "#7c9ea6", ink: "#f4efe8", stone: "#a8a29e", line: "#2a2420", bg: "#100d0b", warn: "#f87171" };
const fmtS = (s) => (s < 10 ? `${s.toFixed(2)}s` : `${s.toFixed(1)}s`);

const atlas = {
  title: `ATLAS · ONE WEBSITE PER TASK · ${scope("atlas_t1", "atlas_warm").n} TASKS`,
  color: C.atlas,
  headline: `${(scope("atlas_t1", "browser_use").med / scope("atlas_t1", "atlas_warm").med).toFixed(1)}× faster than Browser-Use on a repeat`,
  sub: `The first visit is slower while Atlas learns the site; every repeat after that replays the saved script.`,
  rows: [
    { label: "Atlas, repeat", ...scope("atlas_t1", "atlas_warm"), color: C.atlas, bold: true },
    { label: "Browser-Use", ...scope("atlas_t1", "browser_use"), color: C.bu },
    { label: "Playwright MCP", ...scope("atlas_t1", "playwright_mcp"), color: C.pw },
    { label: "Atlas, first visit", ...scope("atlas_t1", "atlas_cold"), color: C.atlas, faded: true },
  ],
};
const savedS = sub(saved, "atlas_warm");
const savedB = sub(saved, "browser_use");
const compass = {
  title: `COMPASS · 2–3 WEBSITES PER TASK · ${compassTasks.length} TASKS`,
  color: C.compass,
  headline: `${(savedB.med / savedS.med).toFixed(0)}× faster than Browser-Use with a saved plan`,
  sub: `On the same ${saved.length} tasks: ${fmtS(savedS.med)} vs ${fmtS(savedB.med)}. When it must re-check live sites it is slower: ${fmtS(median(live.map((t) => t.results.atlas_warm.wall_s)))} vs ${fmtS(median(live.map((t) => t.results.browser_use.wall_s)))}.`,
  rows: [
    { label: `Compass, saved plan (${saved.length} tasks)`, ...savedS, color: C.compass, bold: true },
    { label: `Compass, re-checked live (${live.length})`, ...sub(live, "atlas_warm"), color: C.compass, faded: true },
    { label: "Browser-Use", ...scope("compass_t2", "browser_use"), color: C.bu },
    { label: "Playwright MCP", ...scope("compass_t2", "playwright_mcp"), color: C.pw },
    { label: "Compass, first visit", ...scope("compass_t2", "atlas_cold"), color: C.compass, faded: true },
  ],
};

const W = 1200;
const PAD = 48;
const LABEL_W = 290;
const BAR_X = PAD + LABEL_W;
const BAR_W = W - BAR_X - PAD - 150;
const AXIS_MAX = 20;
const ROW_H = 38;
const x = (s) => BAR_X + (Math.min(s, AXIS_MAX) / AXIS_MAX) * BAR_W;
const esc = (s) => s.replace(/&/g, "&amp;").replace(/</g, "&lt;");

let y = 0;
const parts = [];
function panel(p) {
  parts.push(`<text x="${PAD}" y="${y + 20}" class="mono" font-size="14" font-weight="700" fill="${p.color}" letter-spacing="1">${esc(p.title)}</text>`);
  parts.push(`<text x="${PAD}" y="${y + 58}" class="sans" font-size="30" font-weight="700" fill="${C.ink}">${esc(p.headline)}</text>`);
  parts.push(`<text x="${PAD}" y="${y + 86}" class="sans" font-size="15" fill="${C.stone}">${esc(p.sub)}</text>`);
  y += 112;
  const top = y;
  for (const t of [0, 5, 10, 15, 20]) {
    parts.push(`<line x1="${x(t)}" y1="${top - 6}" x2="${x(t)}" y2="${top + p.rows.length * ROW_H}" stroke="${C.line}" stroke-width="1"/>`);
  }
  for (const r of p.rows) {
    const cy = y + ROW_H / 2;
    const w = Math.max(3, x(r.med) - BAR_X);
    parts.push(`<text x="${PAD}" y="${cy + 5}" class="sans" font-size="16" fill="${r.bold ? C.ink : C.stone}" font-weight="${r.bold ? 700 : 400}">${esc(r.label)}</text>`);
    parts.push(`<rect x="${BAR_X}" y="${cy - 11}" width="${w.toFixed(1)}" height="22" rx="3" fill="${r.color}" opacity="${r.faded ? 0.45 : 1}"/>`);
    parts.push(`<text x="${BAR_X + w + 10}" y="${cy + 5}" class="mono" font-size="15" font-weight="700" fill="${C.ink}">${fmtS(r.med)}</text>`);
    parts.push(`<text x="${W - PAD}" y="${cy + 5}" text-anchor="end" class="mono" font-size="14" fill="${r.passed === r.n ? C.stone : C.stone}">${r.passed}/${r.n} solved</text>`);
    y += ROW_H;
  }
  for (const t of [0, 5, 10, 15, 20]) {
    parts.push(`<text x="${x(t)}" y="${y + 18}" text-anchor="middle" class="mono" font-size="12" fill="${C.stone}">${t}s</text>`);
  }
  y += 56;
}

y = 40;
panel(atlas);
y += 8;
panel(compass);
const H = y + 30;
const foot = `Median seconds per task, lower is better. ${data.total_jobs} live runs on real public websites; the same Claude 5.5 model family for every agent. No agent claimed a wrong answer as finished.`;

const svg = `<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 ${W} ${H}" width="${W}" height="${H}" role="img" aria-labelledby="t d">
  <title id="t">Bench 60: Atlas and Compass against Browser-Use and Playwright MCP</title>
  <desc id="d">${esc(atlas.headline)} (median ${fmtS(atlas.rows[0].med)} vs ${fmtS(atlas.rows[1].med)}). Compass: ${esc(compass.headline)} (${fmtS(savedS.med)} vs ${fmtS(savedB.med)} on the same ${saved.length} tasks); when it re-checks live sites it is slower (${fmtS(compass.rows[1].med)}).</desc>
  <style>
    .sans { font-family: -apple-system, 'Segoe UI', 'Helvetica Neue', Arial, sans-serif; }
    .mono { font-family: ui-monospace, 'SF Mono', 'Cascadia Mono', Consolas, Menlo, monospace; }
  </style>
  <rect width="${W}" height="${H}" rx="16" fill="${C.bg}"/>
  <rect x="0.5" y="0.5" width="${W - 1}" height="${H - 1}" rx="16" fill="none" stroke="${C.line}"/>
  ${parts.join("\n  ")}
  <text x="${PAD}" y="${H - 24}" class="sans" font-size="13" fill="${C.stone}">${esc(foot)}</text>
</svg>
`;
writeFileSync(new URL("../.github/readme/bench60.svg", import.meta.url), svg);
console.log(`wrote .github/readme/bench60.svg (${W}x${H})`);
