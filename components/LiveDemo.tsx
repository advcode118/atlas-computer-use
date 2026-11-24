import type { AgentComparisonAttempt, AtlasStats, LiveDemoAttempt } from "@/lib/stats";
import {
  formatCalls,
  formatDemoSeconds,
  formatRatio,
  formatSecondsFixed,
  formatUsd,
} from "@/lib/format";
import { RailSection } from "./Rail";
import { ChartFrame } from "./ChartFrame";

interface LiveDemoProps {
  demo: AtlasStats["liveDemo"];
  comparison: AtlasStats["agentComparison"];
}

function formatUsdMaybe(value: number | null, decimals?: number): string {
  if (value === null) return "not measured";
  return formatUsd(value, decimals);
}

function formatSecondsMaybe(value: number | null, decimals: number): string {
  if (value === null) return "not measured";
  return formatSecondsFixed(value, decimals);
}

function formatTimesMaybe(value: number | null, decimals: number): string {
  if (value === null) return "not a finite multiplier";
  return `${value.toFixed(decimals)}×`;
}

function ComparisonMetric({
  attempt,
}: {
  attempt: AgentComparisonAttempt;
}) {
  if (attempt.status === "not_run" || attempt.wallS === null) {
    return <span className="font-data text-xs text-faint">not measured</span>;
  }
  const isZero = attempt.status === "pass" && attempt.modelCalls === 0;
  const isAbstain = attempt.status === "abstain";
  const isUnverified = attempt.status === "unverified";
  const pathLabel =
    attempt.path === "exact"
      ? "exact replay"
      : attempt.path === "shape"
        ? "reused script, new value"
        : attempt.path === "write"
          ? "wrote script"
          : attempt.path === "patched"
            ? "patched replay"
            : attempt.path === "browser_loop"
              ? "browser loop"
              : null;
  return (
    <div className="font-data text-xs">
      <div className="flex flex-wrap items-baseline gap-x-2 gap-y-0.5">
        <span className={isZero ? "font-medium text-copper" : isAbstain || isUnverified ? "text-stone" : "text-warm-ink"}>
          {formatDemoSeconds(attempt.wallS)}
        </span>
        <span className={isZero ? "text-copper-soft" : "text-faint"}>
          {attempt.modelCalls === null ? "" : formatCalls(attempt.modelCalls)}
        </span>
        <span className="text-faint">{formatUsdMaybe(attempt.usd, 4)}</span>
      </div>
      <div className="mt-0.5 text-[11px] text-faint">
        {isAbstain ? (
          <span className="inline-flex items-center gap-1.5 text-stone">
            <span className="abstain-swatch" aria-hidden="true" />
            abstained
          </span>
        ) : isUnverified ? (
          <span className="text-stone">unverified</span>
        ) : (
          <span>
            {pathLabel ? `${pathLabel} · ` : ""}
            <span className="text-sage">verified</span>
          </span>
        )}
      </div>
    </div>
  );
}

function AttemptCell({
  attempt,
  isRepeatCol,
}: {
  attempt: LiveDemoAttempt | null;
  isRepeatCol?: boolean;
}) {
  if (!attempt) {
    return <span className="font-data text-xs text-faint">—</span>;
  }

  const isZeroCallPass =
    isRepeatCol && attempt.status === "pass" && attempt.modelCalls === 0;
  const isAbstain = attempt.status === "abstain";
  const isNotRun = attempt.status === "not run";

  const timeClass = isZeroCallPass
    ? "font-medium text-copper"
    : isAbstain || isNotRun
      ? "text-stone"
      : "text-warm-ink";

  const pathLabel =
    attempt.path === "exact"
      ? "exact replay"
      : attempt.path === "shape"
        ? "reused script, new value"
        : attempt.path === "write"
          ? "wrote script"
          : null;

  return (
    <div className="font-data text-xs">
      <div className="flex flex-wrap items-baseline gap-x-2 gap-y-0.5">
        <span className={timeClass}>{formatDemoSeconds(attempt.wallS)}</span>
        <span className={isZeroCallPass ? "text-copper-soft" : "text-faint"}>
          {formatCalls(attempt.modelCalls)}
        </span>
      </div>
      <div className="mt-0.5 text-[11px] text-faint">
        {isNotRun ? (
          <span className="text-stone">stopped by budget</span>
        ) : isAbstain ? (
          <span className="inline-flex items-center gap-1.5 text-stone">
            <span className="abstain-swatch" aria-hidden="true" />
            abstained
          </span>
        ) : (
          <span>
            {pathLabel ? `${pathLabel} · ` : ""}
            <span className="text-sage">verified</span>
          </span>
        )}
      </div>
    </div>
  );
}

function AnswerCell({
  cold,
  warm,
}: {
  cold: LiveDemoAttempt | null;
  warm: LiveDemoAttempt | null;
}) {
  const best = warm?.answer ?? cold?.answer ?? null;
  const abstained =
    best === null && (cold?.status === "abstain" || warm?.status === "abstain");
  const notRun = best === null && warm?.status === "not run";

  if (abstained) {
    return (
      <span className="font-data inline-flex items-center gap-2 rounded-full border border-stage-border bg-surface px-2.5 py-1 text-[11px] text-stone">
        <span className="abstain-swatch" aria-hidden="true" />
        No answer given
      </span>
    );
  }

  if (notRun) {
    return (
      <span className="font-data inline-flex items-center rounded-full border border-dashed border-stage-border bg-surface px-2.5 py-1 text-[11px] text-faint">
        Stopped at budget cap
      </span>
    );
  }

  if (best === null) {
    return <span className="font-data text-xs text-faint">—</span>;
  }

  return (
    <blockquote className="font-data m-0 border-l-2 border-sage/60 pl-2.5 text-xs leading-relaxed text-warm-ink">
      {best}
    </blockquote>
  );
}

export function LiveDemo({ demo, comparison }: LiveDemoProps) {
  const s = demo.summary;
  const atlas = comparison.atlas;
  const own = comparison.own;

  return (
    <RailSection id="live-demo">
      <div className="max-w-[68ch]">
        <h2 className="d8-section-h2">
          Five real websites, run live: four of five sites verified, zero wrong, one honest
          &ldquo;no answer.&rdquo;
        </h2>
        <p className="mt-3 text-base text-stone">
          We ran {s.tasks} real tasks across {s.sites} live public sites in fresh processes: fact
          lookup, PDF download, job search, shopping cart, and restaurant booking. Every repeat of a
          verified task replayed with 0 model calls; when Prezzo skipped showing available times,
          Atlas refused to guess.
        </p>
      </div>

      {/* Same-day paired rerun: Atlas vs same model driving a browser */}
      <ChartFrame
        className="mt-6"
        variant="solid"
        title="Live five-site run"
        badge={`${formatRatio(s.sitesPassed, s.sites)} sites verified · ${s.wrong} wrong · ${formatRatio(s.zeroCallRepeats, s.repeatsAttempted)} zero-call repeats`}
        badgeTone="sage"
        caption={
          <p>
            Fresh process per task ({demo.model}, {demo.date}, code in open PR {demo.prNumber}).
            Every verified output was independently checked against the live site (checksum for the
            GOV.UK PDF, live search results for Teaching Vacancies and The Pi Hut); nothing was
            purchased or booked.
          </p>
        }
      >
        {/* Compact 4-tile summary strip */}
        <div className="mb-5 grid grid-cols-2 gap-3 border-b border-stage-border pb-5 sm:grid-cols-4">
          <div className="rounded-xl border border-stage-border bg-surface px-3.5 py-2.5">
            <div className="font-data text-base font-medium text-sage">
              {formatRatio(s.sitesPassed, s.sites)}
            </div>
            <div className="mt-0.5 text-[11px] text-faint">sites verified</div>
          </div>
          <div className="rounded-xl border border-stage-border bg-surface px-3.5 py-2.5">
            <div className="font-data text-base font-medium text-sage">{s.wrong} wrong</div>
            <div className="mt-0.5 text-[11px] text-faint">
              {s.sitesNotVerified} honest abstain
            </div>
          </div>
          <div className="rounded-xl border border-stage-border bg-surface px-3.5 py-2.5">
            <div className="font-data text-base font-medium text-copper">
              {formatRatio(s.zeroCallRepeats, s.repeatsAttempted)}
            </div>
            <div className="mt-0.5 text-[11px] text-faint">0-call repeats ($0)</div>
          </div>
          <div className="rounded-xl border border-stage-border bg-surface px-3.5 py-2.5">
            <div className="font-data text-base font-medium text-warm-ink">
              ~{formatUsd(s.usdNotionalTotal, 2)}
            </div>
            <div className="mt-0.5 text-[11px] text-faint">
              whole run ({s.tasks} tasks + repeats)
            </div>
          </div>
        </div>

        {/* Desktop 6-column table */}
        <div className="hidden lg:block">
          <table className="w-full table-fixed border-collapse text-left">
            <thead>
              <tr className="border-b border-stage-border font-data text-[11px] text-faint">
                <th scope="col" className="w-[14%] py-2.5 pr-3 font-normal">
                  Site
                </th>
                <th scope="col" className="w-[19%] py-2.5 pr-3 font-normal">
                  Task
                </th>
                <th scope="col" className="w-[13%] py-2.5 pr-3 font-normal">
                  First visit
                </th>
                <th scope="col" className="w-[13%] py-2.5 pr-3 font-normal">
                  Repeat or follow-up
                </th>
                <th scope="col" className="w-[19%] py-2.5 pr-3 font-normal">
                  Answer
                </th>
                <th scope="col" className="w-[22%] py-2.5 font-normal">
                  Note
                </th>
              </tr>
            </thead>
            <tbody className="divide-y divide-stage-border">
              {demo.rows.map((row) => (
                <tr key={row.id} className="align-top">
                  <td className="py-4 pr-3">
                    <div className="text-sm font-medium text-warm-ink">{row.site}</div>
                    <div className="font-data mt-0.5 text-[11px] text-faint">{row.kind}</div>
                  </td>
                  <td className="py-4 pr-3 text-xs leading-relaxed text-warm-ink/90">
                    {row.task}
                  </td>
                  <td className="py-4 pr-3">
                    <AttemptCell attempt={row.cold} />
                  </td>
                  <td className="py-4 pr-3">
                    <AttemptCell attempt={row.warm} isRepeatCol />
                  </td>
                  <td className="py-4 pr-3 break-words">
                    <AnswerCell cold={row.cold} warm={row.warm} />
                  </td>
                  <td className="py-4 text-xs leading-relaxed text-faint">{row.note}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>

        {/* Mobile & tablet stacked cards */}
        <div className="space-y-3.5 lg:hidden">
          {demo.rows.map((row) => (
            <article
              key={`m-${row.id}`}
              className="rounded-2xl border border-stage-border bg-surface p-4"
            >
              <div className="flex flex-wrap items-baseline justify-between gap-2">
                <h3 className="text-sm font-semibold text-warm-ink">{row.site}</h3>
                <span className="font-data text-[11px] text-faint">{row.kind}</span>
              </div>
              <p className="mt-1.5 text-sm leading-snug text-warm-ink/90">{row.task}</p>

              <div className="mt-3.5 grid grid-cols-2 gap-3 border-t border-stage-border pt-3">
                <div>
                  <div className="font-data mb-1 text-[11px] text-faint">First visit</div>
                  <AttemptCell attempt={row.cold} />
                </div>
                <div>
                  <div className="font-data mb-1 text-[11px] text-faint">Repeat or follow-up</div>
                  <AttemptCell attempt={row.warm} isRepeatCol />
                </div>
              </div>

              <div className="mt-3 border-t border-stage-border pt-3">
                <div className="font-data mb-1.5 text-[11px] text-faint">Answer</div>
                <AnswerCell cold={row.cold} warm={row.warm} />
              </div>

              <p className="mt-3 border-t border-stage-border pt-2.5 text-xs leading-relaxed text-faint">
                {row.note}
              </p>
            </article>
          ))}
        </div>
      </ChartFrame>

      <ChartFrame
        className="mt-6"
        variant="solid"
        title="Paired comparison: Atlas vs. same model driving a browser"
        badge={`${formatTimesMaybe(comparison.speedupOwnRepeatOverAtlasRepeat, 2)} faster · ${formatTimesMaybe(comparison.costMultiplierOwnRepeatOverAtlasRepeat, 2)} cheaper on repeats`}
        badgeTone="copper"
        caption={
          <p>
            <span className="font-semibold text-stone">How this was measured:</span>{" "}
            {comparison.date}, {comparison.model}, same {atlas.sites} task prompts in fresh
            processes (separate same-day rerun from the five-site table above, on Atlas code {comparison.atlasCode}; Atlas on Linux with a
            fresh database, no-Atlas Playwright loop on Windows with no saved memory). Windows:
            Atlas {comparison.atlasWindow}; no-Atlas first visits {comparison.ownWindow}; no-Atlas
            exact repeats and Turing follow-up {comparison.ownRepeatWindow} (live pages can change
            between windows). Call caps: {comparison.callCapPerArm} calls per arm (Atlas used {atlas.totalModelCalls} in
            total across first visits, repeats and the follow-up, {atlas.firstModelCalls} of them on
            first visits; no-Atlas used all {own.firstModelCalls} on first visits alone) and{" "}
            {comparison.ownRepeatSessionCallCap} calls on the later no-Atlas repeat session (
            {comparison.ownRepeatSessionModelCalls} recorded, because the last run started under the
            cap and was allowed to finish). USD
            figures are API list-price equivalents from the CLI ledger, not cash charges on the
            subscription. Median repeat cost ratio is undefined because {atlas.zeroCallRepeats} of{" "}
            {atlas.repeatsAttempted} Atlas exact repeats used zero model calls ($0; Teaching
            Vacancies needed a patched replay, giving a finite total cost ratio). Prezzo had no
            repeat in either arm: Atlas abstained ({atlas.abstains}, no answer) and the no-Atlas
            loop stopped at the details step ({own.unverified} unverified, not scored as verified or
            wrong); nothing was bought or booked.
          </p>
        }
      >
        <div className="max-w-[68ch]">
          <h3 className="text-base font-semibold tracking-tight text-warm-ink sm:text-lg">
            Same model, same sites: {formatTimesMaybe(comparison.speedupOwnRepeatOverAtlasRepeat, 2)}{" "}
            faster and {formatTimesMaybe(comparison.costMultiplierOwnRepeatOverAtlasRepeat, 2)}{" "}
            cheaper on repeats.
          </h3>
          <p className="mt-2 text-sm leading-relaxed text-stone">
            On exact repeats (the same question asked again) across {atlas.repeatsAttempted}{" "}
            verified sites, Atlas took {formatSecondsMaybe(atlas.repeatTotalWallS, 2)} total versus{" "}
            {formatSecondsMaybe(own.repeatTotalWallS, 2)} for the same model driving a browser
            itself ({formatTimesMaybe(comparison.speedupOwnRepeatOverAtlasRepeat, 2)} faster on
            totals, {formatTimesMaybe(comparison.speedupOwnRepeatMedianOverAtlasRepeatMedian, 2)} on
            medians: {formatSecondsMaybe(atlas.repeatMedianWallS, 3)} vs{" "}
            {formatSecondsMaybe(own.repeatMedianWallS, 2)}) and cost{" "}
            {formatUsdMaybe(atlas.repeatTotalUsd, 6)} versus{" "}
            {formatUsdMaybe(own.repeatTotalUsd, 6)} (
            {formatTimesMaybe(comparison.costMultiplierOwnRepeatOverAtlasRepeat, 2)} cheaper). Both
            arms: {atlas.wrong} wrong answers.
          </p>
        </div>

        {/* Honest first-visit result, stated plainly up front */}
        <div className="mt-4 rounded-xl border border-stage-border bg-surface px-4 py-3 text-xs leading-relaxed text-stone">
          <span className="font-semibold text-warm-ink">First visit trade-off:</span> on a first
          visit (when Atlas has never seen the site), the no-Atlas loop was faster (median{" "}
          <span className="font-data text-warm-ink">
            {formatSecondsFixed(own.firstMedianWallS, 2)}
          </span>{" "}
          vs{" "}
          <span className="font-data text-warm-ink">
            {formatSecondsFixed(atlas.firstMedianWallS, 2)}
          </span>
          ; Atlas&rsquo;s figure includes mapping the site) and cheaper (
          <span className="font-data text-warm-ink">{formatUsd(own.firstTotalUsd, 3)}</span> vs{" "}
          <span className="font-data text-warm-ink">{formatUsd(atlas.firstTotalUsd, 3)}</span>{" "}
          total). Atlas pays once up front and wins on every repeat.
        </div>

        {/* Compact 4-metric strip */}
        <div className="mt-4 mb-5 grid grid-cols-2 gap-3 border-b border-stage-border pb-5 lg:grid-cols-4">
          <div className="rounded-xl border border-stage-border bg-surface px-3.5 py-2.5">
            <div className="text-[11px] text-faint">Repeat total time</div>
            <div className="font-data mt-0.5 text-base font-medium text-copper">
              {formatSecondsMaybe(atlas.repeatTotalWallS, 2)}
            </div>
            <div className="font-data mt-0.5 text-[11px] text-faint">
              vs {formatSecondsMaybe(own.repeatTotalWallS, 2)} ·{" "}
              {formatTimesMaybe(comparison.speedupOwnRepeatOverAtlasRepeat, 2)} faster
            </div>
          </div>

          <div className="rounded-xl border border-stage-border bg-surface px-3.5 py-2.5">
            <div className="text-[11px] text-faint">Repeat median</div>
            <div className="font-data mt-0.5 text-base font-medium text-copper">
              {formatSecondsMaybe(atlas.repeatMedianWallS, 3)}
            </div>
            <div className="font-data mt-0.5 text-[11px] text-faint">
              vs {formatSecondsMaybe(own.repeatMedianWallS, 2)} ·{" "}
              {formatTimesMaybe(comparison.speedupOwnRepeatMedianOverAtlasRepeatMedian, 2)} faster
            </div>
          </div>

          <div className="rounded-xl border border-stage-border bg-surface px-3.5 py-2.5">
            <div className="text-[11px] text-faint">Repeat cost</div>
            <div className="font-data mt-0.5 text-base font-medium text-copper">
              {formatUsdMaybe(atlas.repeatTotalUsd, 6)}
            </div>
            <div className="font-data mt-0.5 text-[11px] text-faint">
              vs {formatUsdMaybe(own.repeatTotalUsd, 6)} ·{" "}
              {formatTimesMaybe(comparison.costMultiplierOwnRepeatOverAtlasRepeat, 2)} cheaper
            </div>
          </div>

          <div className="rounded-xl border border-stage-border bg-surface px-3.5 py-2.5">
            <div className="text-[11px] text-faint">Wrong answers</div>
            <div className="font-data mt-0.5 text-base font-medium text-sage">{atlas.wrong}</div>
            <div className="font-data mt-0.5 text-[11px] text-faint">
              both arms · {formatRatio(atlas.sitesVerified, atlas.sites)} sites verified
            </div>
          </div>
        </div>

        {/* Desktop per-site comparison table */}
        <div className="hidden lg:block">
          <table className="w-full table-fixed border-collapse text-left">
            <thead>
              <tr className="border-b border-stage-border font-data text-[11px] text-faint">
                <th scope="col" className="w-[16%] py-2.5 pr-3 font-normal">
                  Site
                </th>
                <th scope="col" className="w-[21%] py-2.5 pr-3 font-normal">
                  Atlas first visit
                </th>
                <th scope="col" className="w-[21%] py-2.5 pr-3 font-normal">
                  Atlas repeat
                </th>
                <th scope="col" className="w-[21%] py-2.5 pr-3 font-normal">
                  No-Atlas first visit
                </th>
                <th scope="col" className="w-[21%] py-2.5 font-normal">
                  No-Atlas repeat
                </th>
              </tr>
            </thead>
            <tbody className="divide-y divide-stage-border">
              {comparison.rows.map((row) => (
                <tr key={row.id} className="align-top">
                  <td className="py-3 pr-3 text-sm font-medium text-warm-ink">{row.site}</td>
                  <td className="py-3 pr-3">
                    <ComparisonMetric attempt={row.atlasCold} />
                  </td>
                  <td className="py-3 pr-3">
                    <ComparisonMetric attempt={row.atlasWarm} />
                  </td>
                  <td className="py-3 pr-3">
                    <ComparisonMetric attempt={row.ownCold} />
                  </td>
                  <td className="py-3">
                    <ComparisonMetric attempt={row.ownWarm} />
                  </td>
                </tr>
              ))}
              <tr className="align-top">
                <td className="py-3 pr-3">
                  <div className="text-sm font-medium text-warm-ink">
                    {comparison.followUp.site}
                  </div>
                  <div className="font-data mt-0.5 text-[11px] text-faint">
                    {comparison.followUp.task}
                  </div>
                </td>
                <td className="py-3 pr-3 font-data text-[11px] text-faint" colSpan={2}>
                  <div className="mb-1 text-[11px] text-faint">Atlas follow-up</div>
                  <ComparisonMetric attempt={comparison.followUp.atlas} />
                </td>
                <td className="py-3 font-data text-[11px] text-faint" colSpan={2}>
                  <div className="mb-1 text-[11px] text-faint">No-Atlas follow-up</div>
                  <ComparisonMetric attempt={comparison.followUp.own} />
                </td>
              </tr>
            </tbody>
          </table>
        </div>

        {/* Mobile & tablet stacked cards (zero horizontal overflow at 390px) */}
        <div className="space-y-3 lg:hidden">
          {comparison.rows.map((row) => (
            <article
              key={`cmp-m-${row.id}`}
              className="rounded-2xl border border-stage-border bg-surface p-4"
            >
              <h4 className="text-sm font-semibold text-warm-ink">{row.site}</h4>
              <div className="mt-3 grid grid-cols-2 gap-3 border-t border-stage-border pt-3">
                <div>
                  <div className="font-data mb-1 text-[11px] text-faint">Atlas first visit</div>
                  <ComparisonMetric attempt={row.atlasCold} />
                </div>
                <div>
                  <div className="font-data mb-1 text-[11px] text-faint">Atlas repeat</div>
                  <ComparisonMetric attempt={row.atlasWarm} />
                </div>
                <div>
                  <div className="font-data mb-1 text-[11px] text-faint">No-Atlas first visit</div>
                  <ComparisonMetric attempt={row.ownCold} />
                </div>
                <div>
                  <div className="font-data mb-1 text-[11px] text-faint">No-Atlas repeat</div>
                  <ComparisonMetric attempt={row.ownWarm} />
                </div>
              </div>
            </article>
          ))}

          <article className="rounded-2xl border border-stage-border bg-surface p-4">
            <h4 className="text-sm font-semibold text-warm-ink">{comparison.followUp.site}</h4>
            <p className="font-data mt-0.5 text-[11px] text-faint">{comparison.followUp.task}</p>
            <div className="mt-3 grid grid-cols-2 gap-3 border-t border-stage-border pt-3">
              <div>
                <div className="font-data mb-1 text-[11px] text-faint">Atlas follow-up</div>
                <ComparisonMetric attempt={comparison.followUp.atlas} />
              </div>
              <div>
                <div className="font-data mb-1 text-[11px] text-faint">No-Atlas follow-up</div>
                <ComparisonMetric attempt={comparison.followUp.own} />
              </div>
            </div>
          </article>
        </div>
      </ChartFrame>
    </RailSection>
  );
}
