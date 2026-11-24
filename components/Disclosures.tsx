import type { AtlasStats } from "@/lib/stats";
import {
  cleanDateLabel,
  formatCalls,
  formatExactUsd,
  formatRatio,
  formatRatioX,
  formatRawSeconds,
  formatSecondsFixed,
} from "@/lib/format";

interface DisclosuresProps {
  stats: AtlasStats;
}

export function Disclosures({ stats }: DisclosuresProps) {
  const armBu = stats.headToHead.arms[0];
  const armA = stats.headToHead.arms[1];
  const h6 = stats.heldout6;
  const r0 = stats.heldout5.rounds[0];
  const cmp = stats.modelComparison;

  const items: ReadonlyArray<{ heading: string; body: string }> = [
    {
      heading: "Tuned vs. held-out benchmarks",
      body: `The browser-use head-to-head ran on dev3 (${armBu.n} tasks, ${stats.headToHead.model}), a tuned set with pre-built site maps. Generalization was measured separately on two untuned held-out runs (${h6.model}, no browser-use baseline): heldout6 (${formatRatio(h6.graderPass, h6.n)}, ${h6.sites} unseen sites) and heldout5 r0 (${formatRatio(r0.correct, r0.n)}, ${stats.heldout5.siteCount} unseen sites). All benchmark results are single runs; the new15 breadth check (${stats.heldout5.new15.total}, ${stats.heldout5.new15.model}) used chosen sites and is not a held-out claim.`,
    },
    {
      heading: "First visit vs. repeat",
      body: `Atlas is close to browser-use on the first visit (${formatSecondsFixed(armA.medianS, 1)} vs ${formatSecondsFixed(armBu.medianS, 1)}, ${formatRatio(armA.pass, armA.n)} vs ${formatRatio(armBu.pass, armBu.n)}). The speed and cost advantage (${stats.headToHead.repeatVsBrowserUseSpeedup} faster, ${stats.headToHead.repeatVsBrowserUseCostRatio} cheaper) starts once a verified script is saved.`,
    },
    {
      heading: "Known limits and misses",
      body: `Two dev3 sites (adaic.org and linux.die.net) block headless Chromium; browser-use got past them. On heldout6, ${h6.pageCheckFail} of ${h6.n} tasks matched the expected answer text (${formatRatio(h6.labelExact, h6.n)}) but ended on a different page than the frozen grader requires, so all ${h6.pageCheckFail} are counted as fails and false accepts.`,
    },
    {
      heading: "Live model comparison caveats",
      body: `The live paired comparison (${cleanDateLabel(cmp.date)}; ${cmp.model}) covers ${cmp.sites} public sites plus a follow-up (${cmp.totals.allRuns.atlas.runs} runs per arm) — a demonstration, not a large benchmark. The two arms ran on different machines in separate same-day windows, where live pages can change. ${cmp.arms.baseline.label} was faster and cheaper on first visits (where ${cmp.arms.atlas.label} also maps the site with no model calls and writes and verifies a script) and remained quicker across all ${cmp.totals.allRuns.atlas.runs} runs (${formatRawSeconds(cmp.totals.allRuns.baseline.totalWallS)} vs ${formatRawSeconds(cmp.totals.allRuns.atlas.totalWallS)}); ${cmp.arms.atlas.short} was cheaper overall (${formatExactUsd(cmp.totals.allRuns.atlas.totalUsd)} vs ${formatExactUsd(cmp.totals.allRuns.baseline.totalUsd)}) and wins on repeats (${formatRatioX(cmp.ratios.repeatSpeedupTotal)} faster, ${formatRatioX(cmp.ratios.repeatCostRatioTotal)} cheaper, with ${formatCalls(cmp.totals.exactRepeat.atlas.modelCalls)} for one patched replay). Nothing was purchased or booked.`,
    },
    {
      heading: "Pricing and billing",
      body: "All dollar figures are API-equivalent list prices computed from the run ledgers. Claude runs were billed to a Claude Code subscription.",
    },
    {
      heading: "Continuous verification",
      body: `Every visible number on this page is checked automatically against the audited data/stats.json, and ${stats.architecture.nightlyReplayScripts} saved scripts replay nightly with 0 model calls to catch live site drift.`,
    },
  ];

  return (
    <div className="d8-stage p-5 sm:p-6">
      <dl className="grid grid-cols-1 gap-x-8 gap-y-5 md:grid-cols-2">
        {items.map((item) => (
          <div
            key={item.heading}
            className="border-t border-stage-border pt-4 first:border-t-0 first:pt-0 md:border-t-0 md:pt-0"
          >
            <dt className="text-xs font-semibold text-warm-ink">{item.heading}</dt>
            <dd className="mt-1.5 ml-0 text-xs leading-relaxed text-faint">{item.body}</dd>
          </div>
        ))}
      </dl>
    </div>
  );
}
