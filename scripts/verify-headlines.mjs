#!/usr/bin/env node
// Pairing check: key claims must render exactly as derived from data/stats.json
// (complements verify-stats.mjs, whose number check is set membership).
import { readFileSync } from "node:fs";
const S = JSON.parse(readFileSync(new URL("../data/stats.json", import.meta.url)));
const url = process.argv[2] || "http://localhost:3123/";
const html = await (await fetch(url)).text();
const text = html
  .replace(/<script[\s\S]*?<\/script>|<style[\s\S]*?<\/style>/g, " ")
  .replace(/<[^>]+>/g, " ")
  .replace(/&amp;/g, "&")
  .replace(/&#x27;|&apos;/g, "'")
  .replace(/\s+/g, " ");
const arms = S.head_to_head.denominator_40.arms;
const bu = arms[0];
const a = arms[1];
const d = arms[4];
const h0 = S.heldout.heldout5_r0;
const h6 = S.heldout.heldout6;
const n15 = S.heldout.new15;
const rep = S.head_to_head.replay_bench;
const fastestRep = rep.configs[rep.configs.length - 1];
const leadMult = (s) => s.split(" ")[0].replace(/x$/i, "×");
const need = [
  `${bu.pass}/${bu.n}`,
  `${a.pass}/${a.n}`,
  `${d.pass}/${d.n}`,
  `${bu.median_s} s`,
  `${a.median_s} s`,
  `${d.median_s} s`,
  `$${bu.usd_per_task}`,
  `$${d.usd_per_task}`,
  leadMult(S.head_to_head.derived.repeat_vs_browser_use_median_speedup),
  leadMult(S.head_to_head.derived.repeat_vs_browser_use_cost_ratio),
  `${h0.correct_label_exact}/${h0.n}`,
  `${h0.abstain} abstain`,
  `${h6.grader_pass}/${h6.n}`,
  `${h6.label_exact}/${h6.n}`,
  `${h6.warm_median_s.toFixed(2)} s`,
  `${h6.warm_0_call_median_s.toFixed(3)} s`,
  `${h6.phase_A_first_visit_median_s.toFixed(2)} s`,
  `${h6.warm_0_call_count}/${h6.warm_n}`,
  `${n15.total}`,
];
// Grok Bot vs Grok Bot powered by Atlas (grokbot_comparison, 4 sites; swap-friendly)
const C = S.grokbot_comparison;
const T = C.totals;
const x2 = (v) => `${v.toFixed(2).replace(/0$/, "").replace(/\.$/, "")}×`;
need.push(
  C.arms.baseline.label,
  C.arms.atlas.label,
  `${T.warm_repeat.atlas.total_wall_s} s`,
  `${T.warm_repeat.baseline.total_wall_s} s`,
  `${T.warm_repeat.atlas.median_wall_s} s`,
  `${T.warm_repeat.baseline.median_wall_s} s`,
  `${T.first_visit.atlas.total_wall_s} s`,
  `${T.first_visit.baseline.total_wall_s} s`,
  `${T.first_visit.atlas.median_wall_s} s`,
  `${T.first_visit.baseline.median_wall_s} s`,
  `$${T.first_visit.atlas.total_usd}`,
  `${C.follow_up.baseline.wall_s} s`,
  `${C.follow_up.atlas.wall_s} s`,
  `$${C.follow_up.atlas.usd}`,
  `${T.all_runs.atlas.total_wall_s} s`,
  `${T.all_runs.baseline.total_wall_s} s`,
  x2(C.ratios.warm_speedup_total),
  x2(C.ratios.warm_speedup_median),
  x2(C.ratios.first_visit_atlas_slower_total),
  x2(C.ratios.follow_up_speedup),
  "not reported",
  "list-price equivalent",
  "orchestration overhead",
  ...C.rows.map((r) => `${r.warm_repeat.atlas.wall_s} s`),
  ...C.rows.map((r) => `${r.warm_repeat.baseline.wall_s} s`),
  ...C.rows.map((r) => x2(r.warm_repeat.speedup)),
  ...C.rows.map((r) => `${r.first_visit.baseline.wall_s} s`),
  ...C.rows.map((r) => `${r.first_visit.atlas.wall_s} s`),
);
const mustNot = ["Prezzo", "Claude Sonnet 5.5 on its own", "hybrid", "five sites", "five-site", "Five real websites", "Zero-model site mapping and sub-second replay", "Nightly drift check"];
let bad = 0;
for (const n of need) {
  const ok = text.includes(n);
  if (!ok) bad++;
  console.log(`${ok ? "PASS" : "FAIL"}: "${n}"`);
}
for (const n of mustNot) {
  const ok = !text.toLowerCase().includes(n.toLowerCase());
  if (!ok) bad++;
  console.log(`${ok ? "PASS" : "FAIL"}: absent "${n}"`);
}
console.log(bad ? `${bad} headline claims missing` : `ALL ${need.length} HEADLINE CLAIMS RENDERED`);
process.exit(bad ? 1 : 0);
