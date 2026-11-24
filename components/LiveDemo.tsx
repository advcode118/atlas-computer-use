import type { AtlasStats, LiveDemoAttempt } from "@/lib/stats";
import { formatCalls, formatDemoSeconds, formatRatio, formatUsd } from "@/lib/format";
import { RailSection } from "./Rail";
import { ChartFrame } from "./ChartFrame";

interface LiveDemoProps {
  demo: AtlasStats["liveDemo"];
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

export function LiveDemo({ demo }: LiveDemoProps) {
  const s = demo.summary;

  return (
    <RailSection id="live-demo">
      <div className="max-w-[68ch]">
        <h2 className="d8-section-h2">
          Five real websites, run live: four verified answers, zero wrong, one honest &ldquo;no
          answer.&rdquo;
        </h2>
        <p className="mt-3 text-base text-stone">
          We ran {s.tasks} real tasks across {s.sites} live public sites in fresh processes: fact
          lookup, PDF download, job search, shopping cart, and restaurant booking. Every repeat of a
          verified task replayed with {s.sitesMappedModelCalls} model calls; when Prezzo skipped
          showing available times, Atlas refused to guess.
        </p>
      </div>

      {/* Compact details line */}
      <div className="font-data mt-5 flex flex-wrap items-center gap-2 text-xs text-faint">
        <span className="rounded-full border border-dashed border-stone/40 bg-surface px-3 py-1 text-stone">
          5-site demonstration · not a benchmark
        </span>
        <span className="rounded-full border border-stage-border bg-surface px-3 py-1">
          Run 2 · {demo.date}
        </span>
        <span className="rounded-full border border-stage-border bg-surface px-3 py-1">
          {demo.model}
        </span>
        <span className="rounded-full border border-stage-border bg-surface px-3 py-1">
          PR {demo.prNumber} (open, not merged)
        </span>
      </div>

      <ChartFrame
        className="mt-6"
        variant="dashed"
        title="Live five-site run results (Run 2)"
        badge={`${formatRatio(s.sitesPassed, s.sites)} sites verified · ${s.wrong} wrong`}
        badgeTone="sage"
        caption={
          <div className="space-y-2">
            <p>{demo.timingNote}</p>
            <p>
              Code: {demo.code} Earlier failed GOV.UK proxy attempt used {s.failedAttemptCalls} calls
              (included in the {s.modelCallsTotal}-call total).
            </p>
          </div>
        }
      >
        {/* Summary strip */}
        <div className="mb-5 grid grid-cols-2 gap-3 border-b border-stage-border pb-5 sm:grid-cols-3 lg:grid-cols-6">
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
            <div className="mt-0.5 text-[11px] text-faint">0-call repeats</div>
          </div>
          <div className="rounded-xl border border-stage-border bg-surface px-3.5 py-2.5">
            <div className="font-data text-base font-medium text-warm-ink">
              {s.modelCallsTotal} of {s.callCap}
            </div>
            <div className="mt-0.5 text-[11px] text-faint">call budget used</div>
          </div>
          <div className="rounded-xl border border-stage-border bg-surface px-3.5 py-2.5">
            <div className="font-data text-base font-medium text-warm-ink">
              ~{formatUsd(s.usdNotionalTotal, 2)}
            </div>
            <div className="mt-0.5 text-[11px] text-faint">at API list prices</div>
          </div>
          <div className="rounded-xl border border-stage-border bg-surface px-3.5 py-2.5">
            <div className="font-data text-base font-medium text-warm-ink">
              {s.sitesMappedModelCalls} calls
            </div>
            <div className="mt-0.5 text-[11px] text-faint">to map all {s.sites} sites</div>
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

        {/* Mobile & tablet stacked cards (zero horizontal scroll) */}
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

        {/* Independent checks */}
        <div className="mt-6 border-t border-stage-border pt-5">
          <h3 className="text-sm font-semibold text-warm-ink">Independent verification checks</h3>
          <div className="mt-3 grid grid-cols-1 gap-3 sm:grid-cols-2">
            {demo.independentChecks.map((chk) => (
              <div
                key={chk.host}
                className="rounded-xl border border-stage-border bg-bg px-3.5 py-3"
              >
                <p className="text-xs leading-relaxed text-warm-ink">
                  <span className="font-semibold">{chk.siteLabel}:</span> {chk.plainSummary}
                </p>
                <p className="font-data mt-1.5 text-[11px] leading-relaxed text-faint break-words">
                  {chk.host} · {chk.technicalDetail}
                </p>
              </div>
            ))}
          </div>
        </div>

        {/* Caveats */}
        <div className="mt-5 border-t border-stage-border pt-4">
          <h3 className="text-xs font-semibold text-stone">Demo caveats</h3>
          <ul className="mt-2 list-disc space-y-1 pl-4 text-xs leading-relaxed text-faint">
            {demo.caveats.map((caveat) => (
              <li key={caveat}>{caveat}</li>
            ))}
          </ul>
        </div>
      </ChartFrame>
    </RailSection>
  );
}
