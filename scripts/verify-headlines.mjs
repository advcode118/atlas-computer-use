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
const m = S.mapping.demo5;
const rep = S.head_to_head.replay_bench;
const fastestRep = rep.configs[rep.configs.length - 1];
const L = S.live_demo_5site.summary;
const wikiRow = S.live_demo_5site.rows.find((r) => r.id === "wiki_birth");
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
  `${fastestRep.median_s.toFixed(2)} s`,
  `${m.pages} pages`,
  `${L.sites_passed}/${L.sites}`,
  `${L.wrong} wrong`,
  `${L.zero_call_repeats}/${L.repeats_attempted}`,
  `${wikiRow.warm.wall_s} s`,
  `$${L.usd_notional_total.toFixed(2)}`,
  "Claude Code",
  `${S.agent_comparison.own.first_median_wall_s.toFixed(2)} s`,
  `${S.agent_comparison.atlas.first_median_wall_s.toFixed(2)} s`,
  `${S.agent_comparison.atlas.repeat_median_wall_s.toFixed(3)} s`,
  `$${S.agent_comparison.own.first_total_usd.toFixed(3)}`,
  `$${S.agent_comparison.atlas.first_total_usd.toFixed(3)}`,
  "zero model calls",
  `${S.agent_comparison.atlas.zero_call_repeats}/${S.agent_comparison.atlas.repeats_attempted}`,
  `${S.agent_comparison.own.repeat_median_wall_s.toFixed(2)} s`,
  `${S.agent_comparison.own.repeat_total_wall_s.toFixed(2)} s`,
  `$${S.agent_comparison.own.repeat_total_usd.toFixed(6)}`,
  `${S.agent_comparison.speedup_own_repeat_s_over_atlas_repeat_s.toFixed(2)}×`,
  `${S.agent_comparison.speedup_own_repeat_median_s_over_atlas_repeat_median_s.toFixed(2)}×`,
  `${S.agent_comparison.cost_multiplier_own_repeat_usd_over_atlas_repeat_usd.toFixed(2)}×`,
  S.agent_comparison.own_repeat_window,
];
need.push(
 `${S.hybrid_warm_demo.total_wall_s.toFixed(2)} s`,
 ...S.hybrid_warm_demo.rows.map(r => `${r.wall_s} s`),
 "Known tasks replay with zero model calls",
);
let bad = 0;
for (const n of need) {
  const ok = text.includes(n);
  if (!ok) bad++;
  console.log(`${ok ? "PASS" : "FAIL"}: "${n}"`);
}
console.log(bad ? `${bad} headline claims missing` : `ALL ${need.length} HEADLINE CLAIMS RENDERED`);
process.exit(bad ? 1 : 0);
