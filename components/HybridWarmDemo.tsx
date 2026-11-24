import type { AtlasStats } from "@/lib/stats";
import {
  formatCalls,
  formatExactSeconds,
  formatRatio,
  formatSecondsFixed,
  formatUsd,
} from "@/lib/format";
import { RailSection } from "./Rail";
import { ChartFrame } from "./ChartFrame";

interface HybridWarmDemoProps {
  hybrid: AtlasStats["hybridWarmDemo"];
}

export function HybridWarmDemo({ hybrid }: HybridWarmDemoProps) {
  return (
    <RailSection id="hybrid-demo">
      <div className="max-w-[68ch]">
        <h2 className="d8-section-h2">
          Known tasks replay with zero model calls; unknowns go to a general browser agent.
        </h2>
        <p className="mt-3 text-base text-stone">
          When Atlas already knows a task, it replays the verified script with{" "}
          {hybrid.modelCallsTotal} model calls; anything it cannot replay cleanly is handed to a
          general browser agent instead of being guessed. Warm run: {hybrid.sitesPassed} of{" "}
          {hybrid.sitesRun} sites passed, {hybrid.modelCallsTotal} model calls,{" "}
          {formatUsd(hybrid.usdTotal)}, {formatSecondsFixed(hybrid.totalWallS, 2)} total.
        </p>
      </div>

      <ChartFrame
        className="mt-6"
        variant="dashed"
        title="Hybrid warm replay prototype"
        badge={`${formatRatio(hybrid.sitesPassed, hybrid.sitesRun)} passed · ${hybrid.modelCallsTotal} model calls · ${formatUsd(hybrid.usdTotal)}`}
        badgeTone="copper"
        caption={
          <p>
            <span className="font-semibold text-stone">Caveats:</span> unmerged prototype, one run (
            {hybrid.date}, {hybrid.time}), warm replay only: all {hybrid.sitesRun} tasks had already
            been verified the same day (checked against the live page with no model verifier), so the
            browser-agent handoff was not exercised in this run, and that return path does not yet
            save a new script. Teaching Vacancies replayed a script
            repaired earlier that day ({formatCalls(hybrid.tvRepairCalls)},{" "}
            {formatSecondsFixed(hybrid.tvRepairWallS, 2)} in the paired run). The Pi Hut stops at
            the cart; nothing was bought or booked.
          </p>
        }
      >
        {/* Compact 4-tile summary strip */}
        <div className="mb-5 grid grid-cols-2 gap-3 border-b border-stage-border pb-5 sm:grid-cols-4">
          <div className="rounded-xl border border-stage-border bg-surface px-3.5 py-2.5">
            <div className="text-[11px] text-faint">Sites passed</div>
            <div className="font-data mt-0.5 text-base font-medium text-sage">
              {formatRatio(hybrid.sitesPassed, hybrid.sitesRun)}
            </div>
          </div>
          <div className="rounded-xl border border-stage-border bg-surface px-3.5 py-2.5">
            <div className="text-[11px] text-faint">Model calls</div>
            <div className="font-data mt-0.5 text-base font-medium text-copper">
              {hybrid.modelCallsTotal}
            </div>
          </div>
          <div className="rounded-xl border border-stage-border bg-surface px-3.5 py-2.5">
            <div className="text-[11px] text-faint">Model cost</div>
            <div className="font-data mt-0.5 text-base font-medium text-copper">
              {formatUsd(hybrid.usdTotal)}
            </div>
          </div>
          <div className="rounded-xl border border-stage-border bg-surface px-3.5 py-2.5">
            <div className="text-[11px] text-faint">Total warm time</div>
            <div className="font-data mt-0.5 text-base font-medium text-warm-ink">
              {formatSecondsFixed(hybrid.totalWallS, 2)}
            </div>
          </div>
        </div>

        {/* Per-site HTML bars and verified answers */}
        <div className="space-y-3.5">
          {hybrid.rows.map((row) => {
            const widthPct = Math.max(
              4,
              Math.min(100, Math.round((row.wallS / hybrid.budgetS) * 100))
            );

            return (
              <article
                key={row.id}
                className="rounded-2xl border border-stage-border bg-surface p-4"
              >
                <div className="flex flex-wrap items-baseline justify-between gap-x-4 gap-y-1">
                  <div className="min-w-0">
                    <h3 className="text-sm font-semibold text-warm-ink">{row.site}</h3>
                    <p className="mt-0.5 text-xs text-stone">{row.task}</p>
                  </div>
                  <div className="font-data flex flex-wrap items-baseline gap-x-2.5 gap-y-0.5 text-xs">
                    <span className="font-medium text-copper">
                      {formatExactSeconds(row.wallS)}
                    </span>
                    <span className="text-copper-soft">{formatCalls(row.modelCalls)}</span>
                    <span className="text-faint">{formatUsd(row.usd)}</span>
                    <span className="text-sage">verified</span>
                  </div>
                </div>

                <div className="mt-3 flex items-center gap-3">
                  <div
                    className="h-2 min-w-0 flex-1 overflow-hidden rounded-full bg-bg"
                    aria-hidden="true"
                  >
                    <div
                      className="d8-bar-fill h-full rounded-full bg-copper"
                      style={{ width: `${widthPct}%` }}
                    />
                  </div>
                  <span className="font-data shrink-0 text-[11px] text-faint">
                    of {hybrid.budgetS} s cap
                  </span>
                </div>

                <blockquote className="font-data mt-3 mb-0 border-l-2 border-sage/60 pl-2.5 text-xs leading-relaxed text-warm-ink break-words">
                  {row.answer}
                </blockquote>
              </article>
            );
          })}
        </div>
      </ChartFrame>
    </RailSection>
  );
}
