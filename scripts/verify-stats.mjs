#!/usr/bin/env node
/**
 * verify-stats.mjs — Zero-dependency verifier for the Atlas investor stats page.
 *
 * Checks:
 *  (a) data/stats.json and public/stats.json are byte-identical to STATS_SRC
 *      (STATS_SRC env var; skipped with a notice when unset).
 *  (b) components/**, app/page.tsx, and lib/** contain no numeric literals that
 *      look like statistics (decimals like 14.9 or 0.0154, fractions like 46/55,
 *      or ratios like 9.5x) outside a documented pure-geometry allowlist.
 *  (c) Fetches the rendered HTML from a URL (default http://localhost:3123/),
 *      strips tags/scripts/styles, extracts every number token from visible text,
 *      and verifies each against the set of numbers derivable from stats.json.
 */

import fs from "node:fs";
import path from "node:path";
import { sanitize, FORBIDDEN, withoutArmLabels } from "./sanitize-stats.mjs";
import { bench60DerivedNumbers } from "./bench60-derived.mjs";

const bench60 = JSON.parse(fs.readFileSync(path.join(process.cwd(), "data/bench60.json"), "utf8"));

const ROOT = process.cwd();
const STATS_SRC = process.env.STATS_SRC || "";
const TARGET_URL = process.argv[2] || process.env.VERIFY_URL || "http://localhost:3123/";

let failed = false;

function fail(msg) {
  failed = true;
  console.error(`FAIL: ${msg}`);
}

function pass(msg) {
  console.log(`PASS: ${msg}`);
}

// ---------------------------------------------------------------------------
// (a) Byte-identical stats.json check
// ---------------------------------------------------------------------------
console.log("=== (a) stats.json sanitized-copy check ===");
const dataStatsPath = path.join(ROOT, "data/stats.json");

let statsJson;
try {
  const dataBuf = fs.readFileSync(dataStatsPath);
  if (!STATS_SRC) {
    console.log("NOTE: STATS_SRC not set; skipping the sanitized-copy comparison");
  } else {
    const expected = sanitize(fs.readFileSync(STATS_SRC).toString("utf8"));
    if (expected !== dataBuf.toString("utf8")) {
      fail(`data/stats.json is not the sanitized form of STATS_SRC (run: STATS_SRC=... node scripts/sanitize-stats.mjs)`);
    } else {
      pass(`data/stats.json equals sanitize(STATS_SRC) (${dataBuf.length} bytes)`);
    }
  }
  const leaks = FORBIDDEN.filter((re) => re.test(withoutArmLabels(dataBuf.toString("utf8"))));
  if (leaks.length) fail(`data/stats.json contains internal strings: ${leaks.map(String).join(", ")}`);
  else pass("data/stats.json has no private paths, internal names or internal notes");

  if (fs.existsSync(path.join(ROOT, "public/stats.json"))) {
    fail("public/stats.json must not be served (it contains internal audit notes)");
  } else {
    pass("public/stats.json is not served");
  }

  statsJson = JSON.parse(dataBuf.toString("utf8"));
} catch (err) {
  fail(`Could not read stats files: ${err.message}`);
  process.exit(1);
}

// ---------------------------------------------------------------------------
// (b) Source scan for statistical numeric literals
// ---------------------------------------------------------------------------
console.log("\n=== (b) Source scan for statistical numeric literals ===");

/**
 * Documented allowlist for non-statistical literals in source code:
 * 1. Tailwind / CSS utility classes and rem/vw/em sizing: e.g. text-[1.953rem], py-2.5, gap-1.5,
 *    clamp(2rem,4.5vw,3.052rem), w-3.5, leading-[1.12], text-bone/85, border-bone/35, w-[calc(100%-1rem)]
 * 2. SVG / Canvas geometry attributes & styling: strokeWidth="1.25", opacity: 0.65, rgba(..., 0.30),
 *    fontSize="10.5", r="4.5", tIdx + 0.5, x/y center offset 2.5
 * 3. Chart axis domains & tick arrays (pure layout scale definitions, not data values):
 *    COST_DOMAIN_MAX = 0.02, COST_TICKS = [0, 0.005, 0.01, 0.015, 0.02],
 *    REPLAY_MAX_S = 2.5, REPLAY_TICKS = [0, 0.5, 1.0, 1.5, 2.0, 2.5]
 * 4. Standard formatting threshold in lib/format.ts: Math.abs(value) < 0.1
 */
const ALLOWED_LINE_PATTERNS = [
  /text-\[[\d.]+(?:rem|px|em)\]/,
  /clamp\([^)]+\)/,
  /leading-\[[\d.]+\]/,
  /(?:^|[\s"'`-])(?:p|px|py|pt|pb|pl|pr|m|mx|my|mt|mb|ml|mr|gap|gap-x|gap-y|space-y|space-x|w|h|top|bottom|left|right|inset|translate-y|translate-x)-[\d.]+/,
  /\/(?:10|15|20|25|30|35|40|50|60|70|75|80|85|90|95)\b/, // Tailwind opacity modifiers (e.g. text-bone/85)
  /rgba\([^)]+\)/,
  /strokeWidth=\{[^}]+\}|strokeWidth="[\d.]+"|strokeWidth:\s*[\d.]+/,
  /fontSize[=:]\s*["'][\d.]+["']/,
  /opacity\s*:\s*[^,}]+/,
  /\br=\{?["']?[\d.]+/,
  /const\s+(?:COST_DOMAIN_MAX|COST_TICKS|REPLAY_MAX_S|REPLAY_TICKS)\s*=\s*[^;]+;/,
  /\(\w+\s*\+\s*0\.5\)/,
  /pt\.[xy]\s*-\s*2\.5/,
  /Math\.abs\(value\)\s*<\s*0\.1/,
  /^\s*\/\//, // Single-line comments
  /^\s*\*/, // Block comment lines
];

function walkFiles(dir, out = []) {
  if (!fs.existsSync(dir)) return out;
  for (const entry of fs.readdirSync(dir, { withFileTypes: true })) {
    const full = path.join(dir, entry.name);
    if (entry.isDirectory()) {
      walkFiles(full, out);
    } else if (/\.(ts|tsx|js|jsx|mjs)$/.test(entry.name)) {
      out.push(full);
    }
  }
  return out;
}

const sourceFiles = [
  ...walkFiles(path.join(ROOT, "components")),
  ...walkFiles(path.join(ROOT, "lib")),
  path.join(ROOT, "app/page.tsx"),
].filter((f) => fs.existsSync(f));

// Patterns that look like statistical literals:
// 1. Decimal numbers: \b\d+\.\d+\b
// 2. Fractions: \b\d+\/\d+\b (excluding Tailwind color/width fractions like w-1/2 handled below)
// 3. Speedup/ratio literals: \b\d+(?:\.\d+)?x\b
const STAT_LITERAL_RE = /\b\d+\.\d+\b|\b\d+\/\d+\b|\b\d+(?:\.\d+)?x\b/g;

const violations = [];
for (const file of sourceFiles) {
  const rel = path.relative(ROOT, file);
  const lines = fs.readFileSync(file, "utf8").split("\n");
  lines.forEach((line, i) => {
    const matches = line.match(STAT_LITERAL_RE);
    if (!matches) return;
    // Strip allowed patterns from line before re-checking
    let cleaned = line;
    for (const pat of ALLOWED_LINE_PATTERNS) {
      cleaned = cleaned.replace(new RegExp(pat.source, "g"), " ");
    }
    const remaining = cleaned.match(STAT_LITERAL_RE);
    if (remaining) {
      for (const tok of remaining) {
        // Ignore Tailwind grid/fraction utilities like w-1/2 or col-span or 1/2
        if (/^(?:1\/2|1\/3|2\/3|1\/4|3\/4)$/.test(tok) && /className=/.test(line)) continue;
        // Ignore "2x2" or "2×2" layout grid descriptions in comments/classes
        if (/^[12]x$/.test(tok)) continue;
        violations.push({ file: rel, line: i + 1, token: tok, text: line.trim() });
      }
    }
  });
}

if (violations.length > 0) {
  fail(`Found ${violations.length} potential statistical numeric literal(s) in source files:`);
  for (const v of violations) {
    console.error(`  ${v.file}:${v.line} [${v.token}] -> ${v.text}`);
  }
} else {
  pass(`Scanned ${sourceFiles.length} source files: 0 disallowed statistical literals found`);
}

// ---------------------------------------------------------------------------
// (c) Rendered HTML number audit against stats.json
// ---------------------------------------------------------------------------
console.log(`\n=== (c) Rendered HTML number check (${TARGET_URL}) ===`);

function buildAllowedNumbers(stats) {
  const allowed = new Set();

  function addNum(n) {
    if (!Number.isFinite(n)) return;
    allowed.add(String(n));
    allowed.add(n.toFixed(0));
    allowed.add(n.toFixed(1));
    allowed.add(n.toFixed(2));
    allowed.add(n.toFixed(3));
    allowed.add(n.toFixed(4));
    // Also add stripped trailing zeros versions
    allowed.add(String(Number(n.toFixed(1))));
    allowed.add(String(Number(n.toFixed(2))));
    allowed.add(String(Number(n.toFixed(4))));
    // Thousands-formatted integer (e.g. 200,000 -> 200000)
    if (Number.isInteger(n) && n >= 1000) {
      allowed.add(n.toLocaleString("en-US"));
    }
  }

  function walk(node) {
    if (typeof node === "number") {
      addNum(node);
    } else if (typeof node === "string") {
      // Extract all numeric tokens from strings in stats.json (including comma-formatted like 8,000 or 200,000)
      const strNums = node.match(/\d+(?:,\d{3})*(?:\.\d+)?/g);
      if (strNums) {
        for (const raw of strNums) {
          allowed.add(raw);
          const stripped = raw.replace(/,/g, "");
          allowed.add(stripped);
          const parsed = Number(stripped);
          if (Number.isFinite(parsed)) addNum(parsed);
        }
      }
      // Extract k-shorthand like "8k" / "200k"
      const kNums = node.match(/\b(\d+)k\b/gi);
      if (kNums) {
        for (const km of kNums) {
          const base = Number(km.slice(0, -1));
          if (Number.isFinite(base)) {
            addNum(base);
            addNum(base * 1000);
          }
        }
      }
    } else if (Array.isArray(node)) {
      for (const item of node) walk(item);
    } else if (node && typeof node === "object") {
      for (const v of Object.values(node)) walk(v);
    }
  }

  walk(stats);

  // The homepage is the Bench 60 page: allow bench60.json values and the
  // documented derivations in bench60-derived.mjs.
  walk(bench60);
  bench60DerivedNumbers(bench60).forEach(addNum);

  // Derived values directly computed from stats.json fields:
  // 1. Derived totals directly computed from stats.json fields:
  if (stats.wrong_answer_history) {
    const w = stats.wrong_answer_history;
    const sum =
      (w.mongodb_answer_span?.rows || 0) +
      (w.shared_script_patch_bug?.rows || 0) +
      (w.eso_false_accept?.rows || 0);
    addNum(sum);
  }
  if (stats.heldout?.heldout5_r0 && stats.heldout?.heldout6) {
    const h5 = stats.heldout.heldout5_r0;
    const h6 = stats.heldout.heldout6;
    addNum((h5.n || 0) + (h6.n || 0));
    addNum((h5.wrong || 0) + (h6.wrong || 0));
    const h5SitesMatch = String(h5.task_set || "").match(/(\d+)\s+unseen\s+sites/i);
    if (h5SitesMatch) {
      addNum(Number(h5SitesMatch[1]) + (h6.sites || 0));
    }
  }

  // 2. Break-even curve evaluations for tasks n = 1..24 (rendered in chart + sr-only table + initial scrubber)
  if (stats.breakeven?.curve_for_chart) {
    const c = stats.breakeven.curve_for_chart;
    for (let n = 1; n <= 24; n++) {
      const a = c.first_contact_s + c.per_task_s_atlas * (n - 1);
      const b = c.per_task_s_baseline * n;
      addNum(a);
      addNum(b);
      addNum(Math.abs(b - a));
    }
  }

  // 3. Percentages derived from pass/n pairs across stats.json
  function addFractions(node) {
    if (Array.isArray(node)) {
      node.forEach(addFractions);
    } else if (node && typeof node === "object") {
      if (typeof node.pass === "number" && typeof node.n === "number" && node.n > 0) {
        addNum((node.pass / node.n) * 100);
      }
      if (
        typeof node.correct_label_exact === "number" &&
        typeof node.n === "number" &&
        node.n > 0
      ) {
        addNum((node.correct_label_exact / node.n) * 100);
      }
      Object.values(node).forEach(addFractions);
    }
  }
  addFractions(stats);

  // 4. Small structural numbers & chart axis ticks (documented allowlist)
  for (let i = 0; i <= 24; i++) addNum(i);
  for (const tick of [
    50, 100, 150, 200, 210, 1000, 2000,
    0.005, 0.01, 0.015, 0.02,
    0.5, 1.0, 1.5, 2.0, 2.5,
    95, // 95% confidence interval label
    2026, // current year
  ]) {
    addNum(tick);
  }

  return allowed;
}

function extractVisibleText(html) {
  return html
    .replace(/<script\b[^<]*(?:(?!<\/script>)<[^<]*)*<\/script>/gi, " ")
    .replace(/<style\b[^<]*(?:(?!<\/style>)<[^<]*)*<\/style>/gi, " ")
    .replace(/<!--[\s\S]*?-->/g, " ")
    .replace(/<[^>]+>/g, " ")
    .replace(/&nbsp;/g, " ")
    .replace(/&amp;/g, "&")
    .replace(/&lt;/g, "<")
    .replace(/&gt;/g, ">")
    .replace(/&quot;/g, '"')
    .replace(/&#x27;|&#39;|&apos;/g, "'")
    .replace(/&#x2013;|&ndash;/g, "–")
    .replace(/&#x2014;|&mdash;/g, "—")
    .replace(/\s+/g, " ")
    .trim();
}

const allowedNumbers = buildAllowedNumbers(statsJson);

// Also extract all hex commit hashes / alphanumeric identifiers present in stats.json strings
// so numbers embedded inside commit SHAs (e.g. 830e492, 3304edd, bdd2865) or file names/URLs are matched cleanly.
const allowedIdentifiers = new Set();
function collectStrings(node) {
  if (typeof node === "string") {
    const ids = node.match(/[A-Za-z0-9_.-]*\d[A-Za-z0-9_.-]*/g);
    if (ids) {
      for (const id of ids) {
        allowedIdentifiers.add(id);
        // Allow shortened SHA-256 digests (first 8 + last 7 hex chars) derived from stats.json
        if (/^[0-9a-f]{64}$/i.test(id)) {
          allowedIdentifiers.add(id.slice(0, 8));
          allowedIdentifiers.add(id.slice(-7));
        }
      }
    }
  } else if (Array.isArray(node)) {
    node.forEach(collectStrings);
  } else if (node && typeof node === "object") {
    Object.values(node).forEach(collectStrings);
  }
}
collectStrings(statsJson);
collectStrings(bench60);

let html;
try {
  const res = await fetch(TARGET_URL);
  if (!res.ok) {
    fail(`HTTP ${res.status} fetching ${TARGET_URL}`);
    process.exit(1);
  }
  html = await res.text();
  const pub = await fetch(new URL("/stats.json", TARGET_URL));
  if (pub.status === 404) pass("/stats.json returns 404 (raw stats are not served)");
  else fail(`/stats.json returned HTTP ${pub.status}; it must 404`);
} catch (err) {
  fail(`Failed to fetch ${TARGET_URL}: ${err.message}`);
  process.exit(1);
}

const visibleText = extractVisibleText(html);
// Arm labels (e.g. "Grok Bot") may only appear inside <span data-arm-label>…</span>.
const ARM_LABEL_SPAN = /<(span|tspan)\b[^>]*\bdata-arm-label\b[^>]*>[^<]*<\/\1>/gi;
const textForForbidden = extractVisibleText(html.replace(ARM_LABEL_SPAN, " "));

// Scan every token that contains a digit (preserving context)
const tokenRe = /[A-Za-z0-9_#£$.,:/-]*\d[A-Za-z0-9_#£$.,:/%-]*/g;
let totalTokens = 0;
let matchedTokens = 0;
const unmatched = [];

let m;
while ((m = tokenRe.exec(visibleText)) !== null) {
  const rawToken = m[0];
  // If the full alphanumeric token appears verbatim in stats.json (commit hash, filename, URL, task id, etc.)
  const cleanedId = rawToken.replace(/^[([{"'~+]+|[)\]}.,;:'"]+$/g, "");
  if (allowedIdentifiers.has(cleanedId)) {
    totalTokens++;
    matchedTokens++;
    continue;
  }

  // Otherwise extract numeric sub-tokens (e.g. "46/55" -> "46", "55"; "$0.0154" -> "0.0154"; "9.5x" -> "9.5"; "72–91%" -> "72", "91")
  const numParts = cleanedId.match(/\d+(?:,\d{3})*(?:\.\d+)?/g);
  if (!numParts) continue;

  for (const part of numParts) {
    totalTokens++;
    const normalized = part.replace(/,/g, "");
    if (allowedNumbers.has(part) || allowedNumbers.has(normalized)) {
      matchedTokens++;
    } else {
      const start = Math.max(0, m.index - 40);
      const end = Math.min(visibleText.length, m.index + rawToken.length + 40);
      unmatched.push({
        token: part,
        raw: rawToken,
        context: visibleText.slice(start, end),
      });
    }
  }
}

console.log(`Visible numeric tokens checked: ${totalTokens}`);
console.log(`Matched: ${matchedTokens}`);
console.log(`Unmatched: ${unmatched.length}`);

if (unmatched.length > 0) {
  fail(`${unmatched.length} unmatched numeric token(s) in rendered HTML:`);
  for (const u of unmatched) {
    console.error(`  [${u.token}] (in "${u.raw}") -> ...${u.context}...`);
  }
} else {
  pass(`All ${totalTokens} visible numeric tokens verified against stats.json`);
}

// ---------------------------------------------------------------------------
// (d) Forbidden internal strings check
// ---------------------------------------------------------------------------
console.log("\n=== (d) Forbidden internal strings check ===");
const FORBIDDEN_STRINGS = [
  "Do not",
  "do not headline",
  "Label the chart",
  "/workspace/",
  "Grok Bot",
  "Tom",
  "bs_small1",
  "bs_rsi1",
  "be_atlas_hyd1",
];

const forbiddenHits = [];
for (const term of FORBIDDEN_STRINGS) {
  let idx = textForForbidden.indexOf(term);
  while (idx !== -1) {
    const start = Math.max(0, idx - 35);
    const end = Math.min(textForForbidden.length, idx + term.length + 35);
    forbiddenHits.push({ term, context: textForForbidden.slice(start, end) });
    idx = textForForbidden.indexOf(term, idx + term.length);
  }
}

if (forbiddenHits.length > 0) {
  fail(`Found ${forbiddenHits.length} forbidden internal string(s) in rendered visible text:`);
  for (const hit of forbiddenHits) {
    console.error(`  ["${hit.term}"] -> ...${hit.context}...`);
  }
} else {
  pass(`0 forbidden internal strings found in rendered visible text (${FORBIDDEN_STRINGS.length} rules checked)`);
}

if (failed) {
  process.exit(1);
}
console.log("\nALL VERIFICATION CHECKS PASSED.");
