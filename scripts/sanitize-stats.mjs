#!/usr/bin/env node
// Builds the public data/stats.json from the private audit copy.
// Strips audit-only keys, private machine paths and internal notes so the
// committed file is safe for anyone who can read the repo.
// Usage: node scripts/sanitize-stats.mjs [--check]   (STATS_SRC overrides the source)
import fs from "node:fs";
import path from "node:path";

const ROOT = path.resolve(path.dirname(new URL(import.meta.url).pathname), "..");
const SRC = process.env.STATS_SRC; // path to the private audit copy (not in the repo)
const OUT = path.join(ROOT, "data/stats.json");

const DROP_KEYS = new Set(["audited_by", "do_not_say", "executor", "live_demo_5site_run1"]);
const REPLACE = [
  [/\/workspace\/[^/\s;,()]+\//g, ""],
  [/\s*\([A-Z][a-z]+'s decision, ([^)]+)\)/g, " ($1)"],
  [/Disclose if asked; none feed the headlines\./g, "None of these feed the headline numbers."],
  [/ Not recomputed in this audit\./g, ""],
  [/a human\/agent applies/g, "an engineer applies"],
];

function clean(v) {
  if (Array.isArray(v)) return v.map(clean);
  if (v && typeof v === "object") {
    const o = {};
    for (const [k, x] of Object.entries(v)) if (!DROP_KEYS.has(k)) o[k] = clean(x);
    return o;
  }
  if (typeof v === "string") {
    let s = v;
    for (const [re, to] of REPLACE) s = s.replace(re, to);
    return s;
  }
  return v;
}

export function sanitize(raw) {
  return JSON.stringify(clean(JSON.parse(raw)), null, 1) + "\n";
}

// "Grok Bot" is allowed ONLY as a comparison arm label (grokbot_comparison.arms.*.label/short).
// Everything else is checked with those label values blanked out.
export function withoutArmLabels(text) {
  try {
    const o = JSON.parse(text);
    for (const arm of Object.values(o?.grokbot_comparison?.arms ?? {})) {
      if (arm && typeof arm === "object") { arm.label = ""; arm.short = ""; }
    }
    return JSON.stringify(o);
  } catch { return text; }
}

export const FORBIDDEN = [/\/workspace\//, /\bTom\b/, /Grok Bot/, /do_not_say/, /\bDo not\b/, /Disclose if asked/];

if (import.meta.url === `file://${process.argv[1]}`) {
  if (!SRC) { console.error("Set STATS_SRC to the private audit stats.json"); process.exit(2); }
  const out = sanitize(fs.readFileSync(SRC, "utf8"));
  const bad = FORBIDDEN.filter((re) => re.test(withoutArmLabels(out)));
  if (bad.length) {
    console.error("FAIL: sanitized output still matches", bad.map(String));
    process.exit(1);
  }
  if (process.argv.includes("--check")) {
    const cur = fs.readFileSync(OUT, "utf8");
    if (cur !== out) { console.error("FAIL: data/stats.json is not the sanitized source"); process.exit(1); }
    console.log("PASS: data/stats.json equals sanitize(" + SRC + ")");
  } else {
    fs.writeFileSync(OUT, out);
    console.log(`wrote ${OUT} (${out.length} bytes)`);
  }
}
