import type { AtlasStats, HeadToHeadArm, LiveDemoAttempt } from "@/lib/stats";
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
  mapping: AtlasStats["mapping"];
  buBaseline: HeadToHeadArm;
  buModel: string;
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

export function LiveDemo({ demo, mapping, buBaseline, buModel }: LiveDemoProps) {
  const s = demo.summary;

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

      {/* Powering an agent (e.g. Grok Bot) through Atlas vs a standalone browser loop */}
      <div className="mt-6 grid grid-cols-1 gap-4 lg:grid-cols-2">
        <div className="rounded-2xl border border-stage-border bg-surface p-5">
          <div className="flex items-center justify-between gap-2">
            <h3 className="text-sm font-semibold text-stone">
              Running an agent&apos;s own browser loop (e.g. Grok Bot)
            </h3>
            <span className="font-data rounded-full border border-stage-border bg-bg px-2.5 py-0.5 text-[11px] text-faint">
              pays every run
            </span>
          </div>
          <p className="mt-2.5 text-xs leading-relaxed text-faint">
            Without a saved-script layer, a browser agent has to inspect the page and call its model
            across multiple steps on every single visit — paying full latency and API cost again
            every time a workflow repeats. For a measured loop baseline (browser-use on the{" "}
            {buBaseline.n}-task benchmark, {buModel}, separate run), that costs{" "}
            <span className="font-data text-stone">{formatUsd(buBaseline.usdPerTask, 4)}</span> and{" "}
            <span className="font-data text-stone">
              {formatSecondsFixed(buBaseline.medianS, 1)}
            </span>{" "}
            median every time.
          </p>
        </div>

        <div className="rounded-2xl border border-copper/40 bg-surface p-5">
          <div className="flex items-center justify-between gap-2">
            <h3 className="text-sm font-semibold text-warm-ink">
              Powering an agent (e.g. Grok Bot) through Atlas
            </h3>
            <span className="font-data rounded-full border border-copper/40 bg-bg px-2.5 py-0.5 text-[11px] text-copper-soft">
              {formatUsd(mapping.usd)} map · 0 calls on repeat
            </span>
          </div>
          <p className="mt-2.5 text-xs leading-relaxed text-stone">
            Atlas sits beneath the agent and turns repeated web workflows into verified scripts.
            Mapping all {s.sites} sites cost {formatUsd(mapping.usd)} ({s.sitesMappedModelCalls}{" "}
            model calls). The entire {s.tasks}-task live run below — including first visits,
            repeats, and retries — cost ~{formatUsd(s.usdNotionalTotal, 2)} at API list prices (
            {demo.model}; Grok Bot itself was not benchmarked). After the first pass,{" "}
            <span className="text-warm-ink">
              {formatRatio(s.zeroCallRepeats, s.repeatsAttempted)} verified repeats ran with 0 model
              calls ($0)
            </span>
            , and the Wikipedia new-value follow-up reused the saved script with 1 verifier call.
          </p>
        </div>
      </div>

      <ChartFrame
        className="mt-5"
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
    </RailSection>
  );
}
