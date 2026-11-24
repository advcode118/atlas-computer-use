import type { ModelComparisonData, ModelComparisonRun } from "@/lib/stats";
import {
  formatCalls,
  formatExactUsd,
  formatRatio,
  formatRatioX,
  formatRawSeconds,
  formatUsd,
} from "@/lib/format";
import { RailSection } from "./Rail";
import { ChartFrame } from "./ChartFrame";

interface ModelComparisonProps {
  comparison: ModelComparisonData;
}

function RunCell({
  run,
  highlightZero,
}: {
  run: ModelComparisonRun;
  highlightZero?: boolean;
}) {
  const isZero = Boolean(highlightZero && run.modelCalls === 0 && run.status === "pass");
  return (
    <div className="font-data text-xs">
      <div className="flex flex-wrap items-baseline gap-x-2 gap-y-0.5">
        <span className={isZero ? "font-semibold text-copper" : "text-warm-ink"}>
          {formatRawSeconds(run.wallS)}
        </span>
        <span className={isZero ? "text-copper-soft" : "text-faint"}>
          {formatCalls(run.modelCalls)}
        </span>
        <span className="text-faint">{formatUsd(run.usd, 4)}</span>
      </div>
      <div className="mt-0.5 text-[11px] leading-snug text-faint">
        <span>{run.how}</span>
        {" · "}
        <span className="text-sage">{run.status === "pass" ? "verified" : run.status}</span>
      </div>
    </div>
  );
}

export function ModelComparison({ comparison }: ModelComparisonProps) {
  const { arms, totals, ratios, phases, windows } = comparison;
  const first = totals.firstVisit;
  const repeat = totals.exactRepeat;
  const follow = totals.followUp;
  const allRuns = totals.allRuns;

  const phaseBars = [
    {
      id: "first_visit",
      label: "First visit",
      subtitle: `${comparison.sites} live sites`,
      badge: `${formatRatioX(ratios.firstVisitAtlasSlowdownTotal)} slower (${arms.atlas.short})`,
      badgeTone: "neutral" as const,
      baseline: first.baseline,
      atlas: first.atlas,
      atlasWins: false,
    },
    {
      id: "exact_repeat",
      label: "Exact repeat",
      subtitle: `${comparison.sites} live sites`,
      badge: `${formatRatioX(ratios.repeatSpeedupTotal)} faster · ${formatRatioX(ratios.repeatCostRatioTotal)} cheaper`,
      badgeTone: "copper" as const,
      baseline: repeat.baseline,
      atlas: repeat.atlas,
      atlasWins: true,
    },
    {
      id: "follow_up",
      label: "Follow-up",
      subtitle: `${follow.atlas.verified} new-value task`,
      badge: `${formatRatioX(ratios.followUpSpeedup)} faster`,
      badgeTone: "copper" as const,
      baseline: follow.baseline,
      atlas: follow.atlas,
      atlasWins: true,
    },
  ];

  const maxPhaseWallS = Math.max(
    ...phaseBars.flatMap((p) => [p.baseline.totalWallS, p.atlas.totalWallS])
  );

  const barPct = (wallS: number): number => {
    if (maxPhaseWallS <= 0) return 0;
    return Math.max(2, Math.min(100, Math.round((wallS / maxPhaseWallS) * 100)));
  };

  const srTable = (
    <table>
      <caption>
        {`${arms.baseline.label} vs ${arms.atlas.label}: time, cost, and model calls by phase`}
      </caption>
      <thead>
        <tr>
          <th scope="col">Phase</th>
          <th scope="col">{`${arms.baseline.short} total time`}</th>
          <th scope="col">{`${arms.baseline.short} cost`}</th>
          <th scope="col">{`${arms.baseline.short} calls`}</th>
          <th scope="col">{`${arms.atlas.short} total time`}</th>
          <th scope="col">{`${arms.atlas.short} cost`}</th>
          <th scope="col">{`${arms.atlas.short} calls`}</th>
        </tr>
      </thead>
      <tbody>
        {phaseBars.map((p) => (
          <tr key={p.id}>
            <td>{p.label}</td>
            <td>{formatRawSeconds(p.baseline.totalWallS)}</td>
            <td>{formatExactUsd(p.baseline.totalUsd)}</td>
            <td>{formatCalls(p.baseline.modelCalls)}</td>
            <td>{formatRawSeconds(p.atlas.totalWallS)}</td>
            <td>{formatExactUsd(p.atlas.totalUsd)}</td>
            <td>{formatCalls(p.atlas.modelCalls)}</td>
          </tr>
        ))}
      </tbody>
    </table>
  );

  return (
    <RailSection id="comparison">
      {/* 1. Headline & 1–2 sentence takeaway */}
      <div className="max-w-[72ch]">
        <h2 className="d8-section-h2">
          {arms.baseline.label} vs. {arms.atlas.label}.
        </h2>
        <p className="mt-3 text-base text-stone">
          Same model ({comparison.model}), same {comparison.sites} live public sites. Asking the
          same question again took{" "}
          <span className="font-data text-warm-ink">
            {formatRawSeconds(repeat.atlas.totalWallS)}
          </span>{" "}
          in total ({arms.atlas.short}) vs{" "}
          <span className="font-data text-warm-ink">
            {formatRawSeconds(repeat.baseline.totalWallS)}
          </span>{" "}
          ({arms.baseline.short}) —{" "}
          <span className="font-data font-medium text-copper">
            {formatRatioX(ratios.repeatSpeedupTotal)} faster
          </span>{" "}
          (medians{" "}
          <span className="font-data text-warm-ink">
            {formatRawSeconds(repeat.atlas.medianWallS)}
          </span>{" "}
          vs{" "}
          <span className="font-data text-warm-ink">
            {formatRawSeconds(repeat.baseline.medianWallS)}
          </span>
          ,{" "}
          <span className="font-data text-copper">
            {formatRatioX(ratios.repeatSpeedupMedian)}
          </span>
          ) — and cost{" "}
          <span className="font-data text-warm-ink">{formatExactUsd(repeat.atlas.totalUsd)}</span>{" "}
          vs{" "}
          <span className="font-data text-warm-ink">
            {formatExactUsd(repeat.baseline.totalUsd)}
          </span>{" "}
          (
          <span className="font-data font-medium text-copper">
            {formatRatioX(ratios.repeatCostRatioTotal)} cheaper
          </span>
          ). Neither side gave a wrong answer.
        </p>
      </div>

      {/* 2. Honest first-visit trade-off, stated plainly up front */}
      <div className="mt-5 rounded-2xl border border-stage-border bg-surface px-5 py-4 text-sm leading-relaxed text-stone">
        <span className="font-semibold text-warm-ink">First-visit trade-off:</span> on a first
        visit, {arms.baseline.label} was faster and cheaper (
        <span className="font-data text-warm-ink">
          {formatRawSeconds(first.baseline.totalWallS)}
        </span>{" "}
        vs{" "}
        <span className="font-data text-warm-ink">{formatRawSeconds(first.atlas.totalWallS)}</span>{" "}
        total,{" "}
        <span className="font-data text-warm-ink">
          {formatRatioX(ratios.firstVisitAtlasSlowdownTotal)}
        </span> quicker; medians{" "}
        <span className="font-data text-warm-ink">
          {formatRawSeconds(first.baseline.medianWallS)}
        </span>{" "}
        vs{" "}
        <span className="font-data text-warm-ink">
          {formatRawSeconds(first.atlas.medianWallS)}
        </span>
        ,{" "}
        <span className="font-data text-warm-ink">
          {formatRatioX(ratios.firstVisitAtlasSlowdownMedian)}
        </span> quicker;{" "}
        <span className="font-data text-warm-ink">{formatExactUsd(first.baseline.totalUsd)}</span>{" "}
        vs <span className="font-data text-warm-ink">{formatExactUsd(first.atlas.totalUsd)}</span>
        ), because {arms.atlas.label} maps the site and writes and verifies a script first. It pays
        once up front, then wins on repeats.
      </div>

      {/* 3. Paired horizontal bars by phase (First visit / Exact repeat / Follow-up) */}
      <ChartFrame
        className="mt-6"
        variant="solid"
        title="Time, cost, and model calls by phase"
        badge={`${formatRatioX(ratios.repeatSpeedupTotal)} faster · ${formatRatioX(ratios.repeatCostRatioTotal)} cheaper on repeats`}
        badgeTone="copper"
        srTable={srTable}
      >
        {/* Legend */}
        <div className="mb-5 flex flex-wrap items-center gap-x-6 gap-y-2 border-b border-stage-border pb-3.5 font-data text-xs text-faint">
          <span className="inline-flex items-center gap-2">
            <span className="inline-block h-2.5 w-4 rounded-full bg-baseline" aria-hidden="true" />
            <span>{arms.baseline.label}</span>
          </span>
          <span className="inline-flex items-center gap-2">
            <span className="inline-block h-2.5 w-4 rounded-full bg-copper" aria-hidden="true" />
            <span className="text-warm-ink">{arms.atlas.label}</span>
          </span>
        </div>

        <div className="space-y-6">
          {phaseBars.map((phase) => (
            <div
              key={phase.id}
              className="border-t border-stage-border pt-5 first:border-t-0 first:pt-0"
            >
              <div className="flex flex-wrap items-baseline justify-between gap-2">
                <div>
                  <h3 className="text-sm font-semibold text-warm-ink">{phase.label}</h3>
                  <p className="mt-0.5 text-xs text-faint">{phase.subtitle}</p>
                </div>
                <span
                  className={`font-data inline-flex items-center rounded-full border px-2.5 py-1 text-[11px] leading-none ${
                    phase.badgeTone === "copper"
                      ? "border-copper/40 bg-surface text-copper-soft"
                      : "border-stage-border bg-surface text-stone"
                  }`}
                >
                  {phase.badge}
                </span>
              </div>

              <div className="mt-3.5 space-y-3">
                {/* Baseline arm bar */}
                <div className="sm:grid sm:grid-cols-[116px_minmax(0,1fr)_220px] sm:items-center sm:gap-4">
                  <div className="mb-1 flex items-baseline justify-between gap-2 sm:mb-0 sm:block">
                    <span className="text-xs font-medium text-stone">{arms.baseline.short}</span>
                    <span className="font-data text-xs text-warm-ink sm:hidden">
                      {formatRawSeconds(phase.baseline.totalWallS)}
                    </span>
                  </div>
                  <div className="h-6 w-full overflow-hidden rounded-full bg-bg/85">
                    <div
                      className="d8-bar-fill h-full rounded-full bg-baseline"
                      style={{ width: `${barPct(phase.baseline.totalWallS)}%` }}
                      aria-hidden="true"
                    />
                  </div>
                  <div className="font-data mt-1 flex flex-wrap items-baseline gap-x-2.5 text-xs sm:mt-0 sm:justify-end">
                    <span className="hidden font-medium text-warm-ink sm:inline">
                      {formatRawSeconds(phase.baseline.totalWallS)}
                    </span>
                    <span className="text-stone">{formatExactUsd(phase.baseline.totalUsd)}</span>
                    <span className="text-faint">{formatCalls(phase.baseline.modelCalls)}</span>
                  </div>
                </div>

                {/* Scripted/Atlas arm bar */}
                <div className="sm:grid sm:grid-cols-[116px_minmax(0,1fr)_220px] sm:items-center sm:gap-4">
                  <div className="mb-1 flex items-baseline justify-between gap-2 sm:mb-0 sm:block">
                    <span
                      className={`text-xs font-semibold ${
                        phase.atlasWins ? "text-copper" : "text-warm-ink"
                      }`}
                    >
                      {arms.atlas.short}
                    </span>
                    <span
                      className={`font-data text-xs font-medium sm:hidden ${
                        phase.atlasWins ? "text-copper" : "text-warm-ink"
                      }`}
                    >
                      {formatRawSeconds(phase.atlas.totalWallS)}
                    </span>
                  </div>
                  <div className="h-6 w-full overflow-hidden rounded-full bg-bg/85">
                    <div
                      className="d8-bar-fill h-full rounded-full bg-copper"
                      style={{ width: `${barPct(phase.atlas.totalWallS)}%` }}
                      aria-hidden="true"
                    />
                  </div>
                  <div className="font-data mt-1 flex flex-wrap items-baseline gap-x-2.5 text-xs sm:mt-0 sm:justify-end">
                    <span
                      className={`hidden font-medium sm:inline ${
                        phase.atlasWins ? "text-copper" : "text-warm-ink"
                      }`}
                    >
                      {formatRawSeconds(phase.atlas.totalWallS)}
                    </span>
                    <span className={phase.atlasWins ? "text-copper-soft" : "text-stone"}>
                      {formatExactUsd(phase.atlas.totalUsd)}
                    </span>
                    <span className="text-faint">{formatCalls(phase.atlas.modelCalls)}</span>
                  </div>
                </div>
              </div>
            </div>
          ))}
        </div>

        {/* 5. Totals + medians strip */}
        <div className="mt-6 grid grid-cols-1 gap-3 border-t border-stage-border pt-6 sm:grid-cols-2 lg:grid-cols-4">
          <div className="rounded-xl border border-stage-border bg-surface px-3.5 py-3">
            <div className="text-[11px] font-medium text-faint">
              First visit ({comparison.sites} sites)
            </div>
            <div className="font-data mt-1.5 space-y-1 text-xs">
              <div className="flex items-baseline justify-between gap-2">
                <span className="text-stone">{arms.baseline.short}</span>
                <span className="text-warm-ink">{formatRawSeconds(first.baseline.totalWallS)}</span>
              </div>
              <div className="text-[11px] text-faint">
                median {formatRawSeconds(first.baseline.medianWallS)} ·{" "}
                {formatExactUsd(first.baseline.totalUsd)} · {formatCalls(first.baseline.modelCalls)}
              </div>
              <div className="flex items-baseline justify-between gap-2 pt-1">
                <span className="text-stone">{arms.atlas.short}</span>
                <span className="text-warm-ink">{formatRawSeconds(first.atlas.totalWallS)}</span>
              </div>
              <div className="text-[11px] text-faint">
                median {formatRawSeconds(first.atlas.medianWallS)} ·{" "}
                {formatExactUsd(first.atlas.totalUsd)} · {formatCalls(first.atlas.modelCalls)}
              </div>
            </div>
          </div>

          <div className="rounded-xl border border-copper/35 bg-surface px-3.5 py-3">
            <div className="text-[11px] font-medium text-copper-soft">
              Exact repeat ({comparison.sites} sites)
            </div>
            <div className="font-data mt-1.5 space-y-1 text-xs">
              <div className="flex items-baseline justify-between gap-2">
                <span className="text-copper">{arms.atlas.short}</span>
                <span className="font-semibold text-copper">
                  {formatRawSeconds(repeat.atlas.totalWallS)}
                </span>
              </div>
              <div className="text-[11px] text-faint">
                median {formatRawSeconds(repeat.atlas.medianWallS)} ·{" "}
                {formatExactUsd(repeat.atlas.totalUsd)} · {formatCalls(repeat.atlas.modelCalls)}
              </div>
              <div className="flex items-baseline justify-between gap-2 pt-1">
                <span className="text-stone">{arms.baseline.short}</span>
                <span className="text-warm-ink">
                  {formatRawSeconds(repeat.baseline.totalWallS)}
                </span>
              </div>
              <div className="text-[11px] text-faint">
                median {formatRawSeconds(repeat.baseline.medianWallS)} ·{" "}
                {formatExactUsd(repeat.baseline.totalUsd)} ·{" "}
                {formatCalls(repeat.baseline.modelCalls)}
              </div>
            </div>
          </div>

          <div className="rounded-xl border border-stage-border bg-surface px-3.5 py-3">
            <div className="text-[11px] font-medium text-faint">
              Follow-up ({follow.atlas.verified} new-value run)
            </div>
            <div className="font-data mt-1.5 space-y-1 text-xs">
              <div className="flex items-baseline justify-between gap-2">
                <span className="text-copper">{arms.atlas.short}</span>
                <span className="font-semibold text-copper">
                  {formatRawSeconds(follow.atlas.totalWallS)}
                </span>
              </div>
              <div className="text-[11px] text-faint">
                {formatExactUsd(follow.atlas.totalUsd)} · {formatCalls(follow.atlas.modelCalls)} ·{" "}
                {formatRatioX(ratios.followUpSpeedup)} faster
              </div>
              <div className="flex items-baseline justify-between gap-2 pt-1">
                <span className="text-stone">{arms.baseline.short}</span>
                <span className="text-warm-ink">
                  {formatRawSeconds(follow.baseline.totalWallS)}
                </span>
              </div>
              <div className="text-[11px] text-faint">
                {formatExactUsd(follow.baseline.totalUsd)} ·{" "}
                {formatCalls(follow.baseline.modelCalls)}
              </div>
            </div>
          </div>

          <div className="rounded-xl border border-sage/30 bg-surface px-3.5 py-3">
            <div className="text-[11px] font-medium text-sage">Verification</div>
            <div className="font-data mt-1.5 text-base font-medium text-sage">
              {repeat.atlas.wrong} wrong
            </div>
            <div className="font-data mt-1 text-[11px] leading-relaxed text-faint">
              Both arms verified {formatRatio(first.atlas.verified, comparison.sites)} first visits,{" "}
              {formatRatio(repeat.atlas.verified, comparison.sites)} exact repeats, and{" "}
              {follow.atlas.verified} follow-up ({allRuns.atlas.runs} runs each).
            </div>
          </div>
        </div>

        {/* All measured runs summary line */}
        <div className="mt-4 rounded-xl border border-stage-border bg-surface-2 px-4 py-3.5 text-xs leading-relaxed text-stone">
          <div className="font-data text-warm-ink">
            <span className="font-semibold">
              All measured runs ({allRuns.atlas.runs} runs each):
            </span>{" "}
            {arms.atlas.short}{" "}
            <span className="text-copper">{formatRawSeconds(allRuns.atlas.totalWallS)}</span> /{" "}
            <span className="text-copper">{formatExactUsd(allRuns.atlas.totalUsd)}</span> /{" "}
            <span>{formatCalls(allRuns.atlas.modelCalls)}</span> vs {arms.baseline.short}{" "}
            <span>{formatRawSeconds(allRuns.baseline.totalWallS)}</span> /{" "}
            <span>{formatExactUsd(allRuns.baseline.totalUsd)}</span> /{" "}
            <span>{formatCalls(allRuns.baseline.modelCalls)}</span>.
          </div>
          <p className="mt-1.5 text-stone">
            Across all {comparison.sites} first visits, {comparison.sites} exact repeats and the
            follow-up, {arms.baseline.short} was still quicker overall while {arms.atlas.short} was cheaper and used fewer model calls;{" "}
            {arms.atlas.short} pulls ahead the more often a task repeats.
          </p>
        </div>
      </ChartFrame>

      {/* 4. Per-site table (4 sites + explicit follow-up row) */}
      <ChartFrame
        className="mt-6"
        variant="solid"
        title="Per-site results (first visit, exact repeat, and follow-up)"
        badge={`${comparison.sites} live sites + ${follow.atlas.verified} follow-up`}
      >
        {/* Desktop table */}
        <div className="hidden lg:block">
          <table className="w-full table-fixed border-collapse text-left">
            <thead>
              <tr className="border-b border-stage-border font-data text-[11px] text-faint">
                <th scope="col" className="w-[18%] py-2.5 pr-3 font-normal">
                  Site &amp; task
                </th>
                <th scope="col" className="w-[16%] py-2.5 pr-3 font-normal">
                  {`${arms.baseline.short} · first visit`}
                </th>
                <th scope="col" className="w-[16%] py-2.5 pr-3 font-normal">
                  {`${arms.atlas.short} · first visit`}
                </th>
                <th scope="col" className="w-[16%] py-2.5 pr-3 font-normal">
                  {`${arms.baseline.short} · exact repeat`}
                </th>
                <th scope="col" className="w-[16%] py-2.5 pr-3 font-normal">
                  {`${arms.atlas.short} · exact repeat`}
                </th>
                <th scope="col" className="w-[18%] py-2.5 font-normal">
                  Verified answer
                </th>
              </tr>
            </thead>
            <tbody className="divide-y divide-stage-border">
              {comparison.rows.map((row) => (
                <tr key={row.id} className="align-top">
                  <td className="py-3.5 pr-3">
                    <div className="text-sm font-medium text-warm-ink">{row.site}</div>
                    <div className="mt-0.5 text-xs leading-snug text-faint">{row.task}</div>
                  </td>
                  <td className="py-3.5 pr-3">
                    <RunCell run={row.firstVisit.baseline} />
                  </td>
                  <td className="py-3.5 pr-3">
                    <RunCell run={row.firstVisit.atlas} />
                  </td>
                  <td className="py-3.5 pr-3">
                    <RunCell run={row.exactRepeat.baseline} />
                  </td>
                  <td className="py-3.5 pr-3">
                    <RunCell run={row.exactRepeat.atlas} highlightZero />
                  </td>
                  <td className="py-3.5 break-words">
                    <blockquote className="font-data m-0 border-l-2 border-sage/60 pl-2.5 text-xs leading-relaxed text-warm-ink">
                      {row.exactRepeat.atlas.answer}
                    </blockquote>
                  </td>
                </tr>
              ))}
              {/* Follow-up row (explicitly labelled) */}
              <tr className="bg-surface/40 align-top">
                <td className="py-3.5 pr-3">
                  <div className="flex flex-wrap items-center gap-2">
                    <span className="text-sm font-medium text-warm-ink">
                      {comparison.followUp.site}
                    </span>
                    <span className="font-data rounded-full border border-copper/40 bg-surface px-2 py-0.5 text-[10px] leading-none text-copper-soft">
                      Follow-up
                    </span>
                  </div>
                  <div className="mt-0.5 text-xs leading-snug text-faint">
                    {comparison.followUp.task}
                  </div>
                </td>
                <td className="py-3.5 pr-3" colSpan={2}>
                  <div className="font-data mb-1 text-[11px] text-faint">
                    {`${arms.baseline.short} · follow-up`}
                  </div>
                  <RunCell run={comparison.followUp.baseline} />
                </td>
                <td className="py-3.5 pr-3" colSpan={2}>
                  <div className="font-data mb-1 text-[11px] text-copper-soft">
                    {`${arms.atlas.short} · follow-up`}
                  </div>
                  <RunCell run={comparison.followUp.atlas} />
                </td>
                <td className="py-3.5 break-words">
                  <blockquote className="font-data m-0 border-l-2 border-sage/60 pl-2.5 text-xs leading-relaxed text-warm-ink">
                    {comparison.followUp.atlas.answer}
                  </blockquote>
                </td>
              </tr>
            </tbody>
          </table>
        </div>

        {/* Mobile & tablet stacked cards (390px-safe, no horizontal overflow) */}
        <div className="space-y-3.5 lg:hidden">
          {comparison.rows.map((row) => (
            <article
              key={`m-${row.id}`}
              className="rounded-2xl border border-stage-border bg-surface p-4"
            >
              <h3 className="text-sm font-semibold text-warm-ink">{row.site}</h3>
              <p className="mt-1 text-xs leading-snug text-stone">{row.task}</p>

              <div className="mt-3.5 border-t border-stage-border pt-3">
                <div className="font-data mb-2 text-[11px] text-faint">First visit</div>
                <div className="grid grid-cols-2 gap-3">
                  <div>
                    <div className="mb-1 text-[11px] font-medium text-stone">
                      {arms.baseline.short}
                    </div>
                    <RunCell run={row.firstVisit.baseline} />
                  </div>
                  <div>
                    <div className="mb-1 text-[11px] font-medium text-warm-ink">
                      {arms.atlas.short}
                    </div>
                    <RunCell run={row.firstVisit.atlas} />
                  </div>
                </div>
              </div>

              <div className="mt-3 border-t border-stage-border pt-3">
                <div className="font-data mb-2 text-[11px] text-faint">Exact repeat</div>
                <div className="grid grid-cols-2 gap-3">
                  <div>
                    <div className="mb-1 text-[11px] font-medium text-stone">
                      {arms.baseline.short}
                    </div>
                    <RunCell run={row.exactRepeat.baseline} />
                  </div>
                  <div>
                    <div className="mb-1 text-[11px] font-medium text-copper-soft">
                      {arms.atlas.short}
                    </div>
                    <RunCell run={row.exactRepeat.atlas} highlightZero />
                  </div>
                </div>
              </div>

              <div className="mt-3 border-t border-stage-border pt-3">
                <div className="font-data mb-1.5 text-[11px] text-faint">Verified answer</div>
                <blockquote className="font-data m-0 border-l-2 border-sage/60 pl-2.5 text-xs leading-relaxed text-warm-ink break-words">
                  {row.exactRepeat.atlas.answer}
                </blockquote>
              </div>
            </article>
          ))}

          {/* Mobile follow-up card */}
          <article className="rounded-2xl border border-copper/35 bg-surface p-4">
            <div className="flex flex-wrap items-center gap-2">
              <h3 className="text-sm font-semibold text-warm-ink">{comparison.followUp.site}</h3>
              <span className="font-data rounded-full border border-copper/40 bg-bg px-2 py-0.5 text-[10px] leading-none text-copper-soft">
                Follow-up
              </span>
            </div>
            <p className="mt-1 text-xs leading-snug text-stone">{comparison.followUp.task}</p>

            <div className="mt-3.5 grid grid-cols-2 gap-3 border-t border-stage-border pt-3">
              <div>
                <div className="mb-1 text-[11px] font-medium text-stone">
                  {arms.baseline.short}
                </div>
                <RunCell run={comparison.followUp.baseline} />
              </div>
              <div>
                <div className="mb-1 text-[11px] font-medium text-copper-soft">
                  {arms.atlas.short}
                </div>
                <RunCell run={comparison.followUp.atlas} />
              </div>
            </div>

            <div className="mt-3 border-t border-stage-border pt-3">
              <div className="font-data mb-1.5 text-[11px] text-faint">Verified answer</div>
              <blockquote className="font-data m-0 border-l-2 border-sage/60 pl-2.5 text-xs leading-relaxed text-warm-ink break-words">
                {comparison.followUp.atlas.answer}
              </blockquote>
            </div>
          </article>
        </div>
      </ChartFrame>

      {/* 6. One short "How this was measured" footnote */}
      <div className="mt-5 rounded-2xl border border-stage-border bg-surface px-5 py-4 text-xs leading-relaxed text-faint">
        <p className="font-semibold text-stone">
          How this was measured · {comparison.date} · {comparison.source}
        </p>
        <dl className="mt-2.5 space-y-1.5">
          <div>
            <dt className="inline font-medium text-stone">Phases: </dt>
            <dd className="inline">
              First visit — {phases.firstVisit} Exact repeat — {phases.exactRepeat} Follow-up —{" "}
              {phases.followUp}
            </dd>
          </div>
          <div>
            <dt className="inline font-medium text-stone">Setups: </dt>
            <dd className="inline">
              {arms.baseline.label}: {arms.baseline.setup} {arms.atlas.label}: {arms.atlas.setup}
            </dd>
          </div>
          <div>
            <dt className="inline font-medium text-stone">Time windows: </dt>
            <dd className="font-data inline text-[11px]">
              {arms.atlas.short}: {windows.atlas}; {arms.baseline.short} first visit:{" "}
              {windows.baselineFirstVisit}; {arms.baseline.short} repeat &amp; follow-up:{" "}
              {windows.baselineRepeatAndFollowUp}.
            </dd>
          </div>
          <div>
            <dt className="inline font-medium text-stone">Pricing: </dt>
            <dd className="inline">{comparison.usdNote}</dd>
          </div>
        </dl>
        <ul className="mt-2.5 list-disc space-y-1 border-t border-stage-border pt-2.5 pl-4">
          {comparison.caveats.map((caveat) => (
            <li key={caveat}>{caveat}</li>
          ))}
        </ul>
      </div>
    </RailSection>
  );
}
