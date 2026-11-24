import type { ReactNode } from "react";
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
import { ArmLabel, ArmText } from "./ArmLabel";

interface DisclosuresProps {
  stats: AtlasStats;
}

export function Disclosures({ stats }: DisclosuresProps) {
  const armBu = stats.headToHead.arms[0];
  const armA = stats.headToHead.arms[1];
  const h6 = stats.heldout6;
  const r0 = stats.heldout5.rounds[0];
  const cmp = stats.grokbotComparison;
  const cmpWarm = cmp.totals.warmRepeat;
  const cmpFirst = cmp.totals.firstVisit;
  const cmpAll = cmp.totals.allRuns;

  const items: ReadonlyArray<{ id: string; heading: ReactNode; body: ReactNode }> = [
    {
      id: "benchmarks",
      heading: "Tuned vs. held-out benchmarks",
      body: `The browser-use head-to-head ran on dev3 (${armBu.n} tasks, ${stats.headToHead.model}), a tuned set with pre-built site maps. Generalization was measured separately on two untuned held-out runs (${h6.model}, no browser-use baseline): heldout6 (${formatRatio(h6.graderPass, h6.n)}, ${h6.sites} unseen sites) and heldout5 r0 (${formatRatio(r0.correct, r0.n)}, ${stats.heldout5.siteCount} unseen sites). All benchmark results are single runs; the new15 breadth check (${stats.heldout5.new15.total}, ${stats.heldout5.new15.model}) used chosen sites and is not a held-out claim.`,
    },
    {
      id: "first-vs-repeat",
      heading: "First visit vs. repeat",
      body: `Atlas is close to browser-use on the first visit (${formatSecondsFixed(armA.medianS, 1)} vs ${formatSecondsFixed(armBu.medianS, 1)}, ${formatRatio(armA.pass, armA.n)} vs ${formatRatio(armBu.pass, armBu.n)}). The speed and cost advantage (${stats.headToHead.repeatVsBrowserUseSpeedup} faster, ${stats.headToHead.repeatVsBrowserUseCostRatio} cheaper) starts once a verified script is saved.`,
    },
    {
      id: "limits",
      heading: "Known limits and misses",
      body: `Two dev3 sites (adaic.org and linux.die.net) block headless Chromium; browser-use got past them. On heldout6, ${h6.pageCheckFail} of ${h6.n} tasks matched the expected answer text (${formatRatio(h6.labelExact, h6.n)}) but ended on a different page than the frozen grader requires, so all ${h6.pageCheckFail} are counted as fails and false accepts.`,
    },
    {
      id: "live-comparison",
      heading: (
        <>
          Live <ArmLabel label={cmp.arms.baseline.label} /> comparison caveats
        </>
      ),
      body: (
        <>
          The live paired comparison ({cleanDateLabel(cmp.date)}) covers {cmp.sites} public sites
          plus a follow-up ({cmpAll.atlas.runs} runs per arm) — a demonstration, not a large
          benchmark. The two arms ran in separate same-day windows — {cmp.windows.atlas} vs{" "}
          {cmp.windows.baseline}. <ArmLabel label={cmp.arms.baseline.label} /> was faster on first
          visits ({formatRawSeconds(cmpFirst.baseline.totalWallS)} vs{" "}
          {formatRawSeconds(cmpFirst.atlas.totalWallS)}, where Atlas maps the site with no model
          calls and writes and verifies a script) and remained quicker across all{" "}
          {cmpAll.atlas.runs} runs ({formatRawSeconds(cmpAll.baseline.totalWallS)} vs{" "}
          {formatRawSeconds(cmpAll.atlas.totalWallS)}); <ArmLabel label={cmp.arms.atlas.label} />{" "}
          wins on warm repeats ({formatRatioX(cmp.ratios.warmSpeedupTotal)} faster on totals,{" "}
          {formatRatioX(cmp.ratios.warmSpeedupMedian)} on medians, {cmpWarm.atlas.modelCalls ?? 0}{" "}
          model calls, {formatExactUsd(cmpWarm.atlas.totalUsd ?? 0)}) and on the follow-up (
          {formatRatioX(cmp.ratios.followUpSpeedup)} faster).{" "}
          <ArmText text={cmp.pricingNote} arms={cmp.arms} /> Atlas first-visit cost was{" "}
          {formatExactUsd(cmpFirst.atlas.totalUsd ?? 0)} ({formatCalls(cmpFirst.atlas.modelCalls ?? 0)}
          ). Code: {cmp.code}. Neither arm gave a wrong answer, and nothing was purchased or booked.
        </>
      ),
    },
    {
      id: "pricing",
      heading: "Pricing and billing",
      body: "All dollar figures are API-equivalent list prices computed from the run ledgers. Claude runs were billed to a Claude Code subscription.",
    },
    {
      id: "verification",
      heading: "Continuous verification",
      body: `Every visible number on this page is checked automatically against the audited data/stats.json, and ${stats.architecture.nightlyReplayScripts} saved scripts replay nightly with 0 model calls to catch live site drift.`,
    },
  ];

  return (
    <div className="d8-stage p-5 sm:p-6">
      <dl className="grid grid-cols-1 gap-x-8 gap-y-5 md:grid-cols-2">
        {items.map((item) => (
          <div
            key={item.id}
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
