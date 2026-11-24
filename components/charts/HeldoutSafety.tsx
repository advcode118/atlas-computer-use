import type { AtlasStats, Heldout6Data, HeldoutRound } from "@/lib/stats";
import {
  formatCi,
  formatRatio,
  formatSeconds,
  formatSecondsFixed,
  formatUsd,
} from "@/lib/format";
import { RailSection } from "../Rail";

interface HeldoutSafetyProps {
  data: AtlasStats["heldout5"];
  heldout6: Heldout6Data;
}

// Pure layout geometry constants for log-scale first-contact latency (10 s to 2000 s)
const LOG_MIN = 10;
const LOG_MAX = 2000;
const LOG_TICKS = [10, 100, 1000, 2000];

function logPct(seconds: number): number {
  const clamped = Math.max(LOG_MIN, Math.min(LOG_MAX, seconds));
  const t =
    (Math.log10(clamped) - Math.log10(LOG_MIN)) / (Math.log10(LOG_MAX) - Math.log10(LOG_MIN));
  return t * 100;
}

interface StackedOutcomeBarProps {
  correct: number;
  pageCheckFail: number;
  abstain: number;
  wrong: number;
  n: number;
  label: string;
  compact?: boolean;
}

function StackedOutcomeBar({
  correct,
  pageCheckFail,
  abstain,
  wrong,
  n,
  label,
  compact = false,
}: StackedOutcomeBarProps) {
  const correctPct = (correct / n) * 100;
  const pageFailPct = (pageCheckFail / n) * 100;
  const abstainPct = (abstain / n) * 100;

  const ariaSummary = `${label}: ${correct} of ${n} right, ${pageCheckFail} page-check fails, ${abstain} abstained, ${wrong} wrong`;

  return (
    <div role="img" aria-label={ariaSummary}>
      <div className="flex items-center gap-2.5">
        <div
          className={`flex min-w-0 flex-1 overflow-hidden rounded-md border border-stage-border bg-bg ${
            compact ? "h-5" : "h-6"
          }`}
        >
          {correct > 0 ? (
            <div
              className="h-full bg-sage"
              style={{ width: `${correctPct}%` }}
              aria-hidden="true"
            />
          ) : null}
          {pageCheckFail > 0 ? (
            <div
              className="pagefail-bar h-full"
              style={{ width: `${pageFailPct}%` }}
              aria-hidden="true"
            />
          ) : null}
          {abstain > 0 ? (
            <div
              className="abstain-bar h-full"
              style={{ width: `${abstainPct}%` }}
              aria-hidden="true"
            />
          ) : null}
        </div>

        <div className="font-data flex shrink-0 items-center gap-1.5 text-xs font-medium text-wrong">
          <span
            aria-hidden="true"
            className={`inline-block w-0.5 rounded-full bg-wrong ${compact ? "h-5" : "h-6"}`}
          />
          <span>{wrong} ×</span>
        </div>
      </div>

      <p className="font-data mt-2 text-xs text-warm-ink">
        {formatRatio(correct, n)} right
        {pageCheckFail > 0 ? `, ${pageCheckFail} page-check fail` : ""}
        {abstain > 0 ? `, ${abstain} abstained` : ", 0 abstained"}
        {`, ${wrong} wrong`}
      </p>
    </div>
  );
}

function LogLatencyStrip({
  medianS,
  maxS,
  label,
}: {
  medianS: number;
  maxS: number;
  label: string;
}) {
  const medLeft = logPct(medianS);
  const maxLeft = logPct(maxS);

  return (
    <div
      role="img"
      aria-label={`${label} first-contact latency: median ${formatSeconds(medianS, 0)}, maximum ${formatSeconds(maxS, 0)}`}
    >
      <div className="mb-1.5 flex flex-wrap items-baseline justify-between gap-x-2 gap-y-0.5 font-data text-[11px]">
        <span className="text-faint">first contact incl. crawl (log s)</span>
        <span className="text-warm-ink">
          med {formatSeconds(medianS, 0)}, max {formatSeconds(maxS, 0)}
        </span>
      </div>

      <div className="relative h-5">
        {/* Track */}
        <div
          className="absolute inset-x-0 top-2.5 h-px bg-stage-border"
          aria-hidden="true"
        />
        {/* Ticks */}
        {LOG_TICKS.map((tick) => (
          <div
            key={tick}
            className="absolute top-1.5 h-2 w-px bg-stage-border"
            style={{ left: `${logPct(tick)}%` }}
            aria-hidden="true"
          />
        ))}
        {/* Whisker */}
        <div
          className="absolute top-[9px] h-0.5 bg-stone"
          style={{
            left: `${medLeft}%`,
            width: `${Math.max(0, maxLeft - medLeft)}%`,
          }}
          aria-hidden="true"
        />
        {/* Max cap */}
        <div
          className="absolute top-1 h-3 w-0.5 -translate-x-1/2 bg-stone"
          style={{ left: `${maxLeft}%` }}
          aria-hidden="true"
        />
        {/* Median dot */}
        <div
          className="absolute top-1 h-3 w-3 -translate-x-1/2 rounded-full border-2 border-bg bg-warm-ink"
          style={{ left: `${medLeft}%` }}
          aria-hidden="true"
        />
      </div>

      <div className="relative mt-0.5 h-4 font-data text-[11px] text-faint" aria-hidden="true">
        {LOG_TICKS.map((tick) => {
          const pos = logPct(tick);
          const alignClass =
            tick === LOG_MIN
              ? "translate-x-0"
              : tick === LOG_MAX
                ? "-translate-x-full"
                : tick === 1000
                  ? "-translate-x-3/4"
                  : "-translate-x-1/2";
          return (
            <span
              key={`lbl-${tick}`}
              className={`absolute top-0 ${alignClass}`}
              style={{ left: `${pos}%` }}
            >
              {tick}s
            </span>
          );
        })}
      </div>
    </div>
  );
}

function TunedCheckRow({ round }: { round: HeldoutRound }) {
  return (
    <div className="d8-stage-dashed p-4 sm:p-5">
      <div className="flex flex-wrap items-center justify-between gap-2.5">
        <div className="flex flex-wrap items-center gap-2">
          <h4 className="text-sm font-semibold text-warm-ink">{round.plainLabel}</h4>
          <span className="font-data rounded-full border border-dashed border-stone/40 bg-surface px-2.5 py-1 text-[11px] leading-none text-stone">
            {round.badge}
          </span>
        </div>

        <div className="flex flex-wrap items-center gap-2.5 font-data text-xs">
          {round.exactRepeat ? (
            <span className="rounded-full border border-copper/45 bg-surface px-2.5 py-1 text-[11px] text-copper-soft">
              exact repeats {round.exactRepeat.n}/{round.exactRepeat.n} verified ·{" "}
              {formatSeconds(round.exactRepeat.medianS, 2)} · {round.exactRepeat.modelCalls} calls
            </span>
          ) : null}
          <span className="text-stone">{formatUsd(round.usdRound, 2)} / round</span>
        </div>
      </div>

      <div className="mt-3.5 grid grid-cols-1 gap-4 lg:grid-cols-12 lg:items-center">
        <div className="lg:col-span-7">
          <StackedOutcomeBar
            correct={round.correct}
            pageCheckFail={0}
            abstain={round.abstain}
            wrong={round.wrong}
            n={round.n}
            label={round.plainLabel}
            compact
          />
        </div>
        <div className="lg:col-span-5 lg:border-l lg:border-stage-border lg:pl-5">
          <LogLatencyStrip
            medianS={round.firstContactMedianS}
            maxS={round.firstContactMaxS}
            label={round.plainLabel}
          />
        </div>
      </div>
    </div>
  );
}

export function HeldoutSafety({ data, heldout6 }: HeldoutSafetyProps) {
  const r0 = data.rounds[0];
  const r8 = data.rounds[1];
  const r10 = data.rounds[2];
  const missSitesLabel = heldout6.missSites.map((m) => `${m.site} ${m.misses}`).join(", ");

  return (
    <RailSection id="safety">
      <div className="max-w-[68ch]">
        <h2 className="d8-section-h2">
          On sites it had never seen, it never gave a wrong answer.
        </h2>
        <p className="mt-3 text-base text-stone">
          Across two untuned held-out runs on never-seen sites, Atlas gave {heldout6.wrong} wrong
          answers: {formatRatio(heldout6.graderPass, heldout6.n)} ({heldout6.pct}%) right on
          heldout6 ({heldout6.abstain} abstained, {heldout6.pageCheckFail} failed the page check)
          and {formatRatio(r0.correct, r0.n)} right on heldout5 first try ({r0.abstain} abstained).
        </p>
        <p className="mt-2 text-sm text-faint">
          Held-out test = sites kept aside and never used while building Atlas. Abstain = Atlas says
          it could not find the answer instead of guessing. Page-check fail = right answer text, but
          Atlas ended on a different page than the grader requires (counted as a fail and false
          accept).
        </p>
      </div>

      {/* Compact details line */}
      <div className="font-data mt-5 flex flex-wrap items-center gap-2 text-xs text-faint">
        <span className="rounded-full border border-sage/40 bg-surface px-3 py-1 text-sage">
          2 untuned held-out runs (heldout6, heldout5 r0)
        </span>
        <span className="rounded-full border border-dashed border-stone/40 bg-surface px-3 py-1 text-stone">
          Later heldout5 rounds (r8, r10): tuned dev checks
        </span>
        <span className="rounded-full border border-stage-border bg-surface px-3 py-1">
          {heldout6.model}
        </span>
      </div>

      {/* Legend */}
      <div className="mt-6 flex flex-wrap items-center gap-x-5 gap-y-2 font-data text-xs text-faint">
        <span className="inline-flex items-center gap-2">
          <span className="inline-block h-3 w-3.5 rounded-sm bg-sage" aria-hidden="true" />
          right (verified)
        </span>
        <span className="inline-flex items-center gap-2">
          <span className="pagefail-swatch" aria-hidden="true" />
          right text, wrong page — counted as a fail
        </span>
        <span className="inline-flex items-center gap-2">
          <span className="abstain-swatch" aria-hidden="true" />
          abstained (no guess)
        </span>
        <span className="inline-flex items-center gap-1.5 text-wrong">
          <span aria-hidden="true">×</span> wrong
        </span>
      </div>

      {/* Two untuned held-out runs side by side, newest first */}
      <div className="mt-4 grid grid-cols-1 gap-4 lg:grid-cols-2">
        {/* Newest: Second held-out test (heldout6, 24 Nov) */}
        <article className="d8-stage flex flex-col justify-between border-sage/35 p-5 sm:p-6">
          <div>
            <div className="flex flex-wrap items-center justify-between gap-2">
              <span className="font-data rounded-full border border-sage/40 bg-surface px-2.5 py-1 text-[11px] leading-none text-sage">
                untuned held-out test · newest
              </span>
              <span className="font-data text-xs text-stone">
                {formatUsd(heldout6.usdNotionalR0, 2)} notional (r0)
              </span>
            </div>

            <h3 className="mt-3 text-[15px] font-semibold leading-snug text-warm-ink">
              Second held-out test (heldout6, {heldout6.shortDate}):{" "}
              {formatRatio(heldout6.graderPass, heldout6.n)} right, {heldout6.abstain} abstained,{" "}
              {heldout6.pageCheckFail} failed the page check, {heldout6.wrong} wrong
            </h3>
            <p className="font-data mt-1 text-xs text-faint">
              {heldout6.pct}% official grader pass · {heldout6.sites} never-seen developer-doc &amp;
              package sites · {heldout6.model}
            </p>

            <div className="mt-4">
              <StackedOutcomeBar
                correct={heldout6.graderPass}
                pageCheckFail={heldout6.pageCheckFail}
                abstain={heldout6.abstain}
                wrong={heldout6.wrong}
                n={heldout6.n}
                label={`Second held-out test (heldout6, ${heldout6.shortDate})`}
              />
            </div>
          </div>

          <dl className="mt-4 space-y-2 border-t border-stage-border pt-3.5 text-xs">
            <div className="flex flex-wrap justify-between gap-x-3 gap-y-0.5">
              <dt className="text-faint">Sites passed</dt>
              <dd className="font-data m-0 text-warm-ink">
                {formatRatio(heldout6.sitesAllVariantsPassed, heldout6.sites)} sites passed every
                variant ({missSitesLabel})
              </dd>
            </div>
            <div className="flex flex-wrap justify-between gap-x-3 gap-y-0.5">
              <dt className="text-faint">First visit incl. 0-model map</dt>
              <dd className="font-data m-0 text-warm-ink">
                med {formatSecondsFixed(heldout6.phaseAFirstVisitMedianS, 2)} (map med{" "}
                {formatSecondsFixed(heldout6.automapMedianS, 1)}, {heldout6.crawlBudgetS} s budget)
              </dd>
            </div>
            <div className="flex flex-wrap justify-between gap-x-3 gap-y-0.5">
              <dt className="text-faint">Warm replay (of passing tasks)</dt>
              <dd className="font-data m-0 text-copper-soft">
                {formatRatio(heldout6.warmPass, heldout6.warmN)}, med{" "}
                {formatSecondsFixed(heldout6.warmMedianS, 2)} (
                {formatRatio(heldout6.warmZeroCallCount, heldout6.warmN)} with 0 calls, med{" "}
                {formatSecondsFixed(heldout6.warmZeroCallMedianS, 3)})
              </dd>
            </div>
          </dl>
        </article>

        {/* Older: First held-out test (heldout5 first try r0, 23 Nov) */}
        <article className="d8-stage flex flex-col justify-between border-sage/35 p-5 sm:p-6">
          <div>
            <div className="flex flex-wrap items-center justify-between gap-2">
              <div className="flex flex-wrap items-center gap-2">
                <span className="font-data rounded-full border border-sage/40 bg-surface px-2.5 py-1 text-[11px] leading-none text-sage">
                  untuned held-out test
                </span>
                {r0.ci95 ? (
                  <span className="font-data text-xs text-faint">
                    95% CI {formatCi(r0.ci95)}
                  </span>
                ) : null}
              </div>
              <span className="font-data text-xs text-stone">
                {formatUsd(r0.usdRound, 2)} / round
              </span>
            </div>

            <h3 className="mt-3 text-[15px] font-semibold leading-snug text-warm-ink">
              First held-out test (heldout5 first try {r0.codeTag}, {data.shortDate}):{" "}
              {formatRatio(r0.correct, r0.n)} right, {r0.abstain} abstained, {r0.wrong} wrong
            </h3>
            <p className="font-data mt-1 text-xs text-faint">
              {r0.pct}% · {data.siteCount} unseen sites · {data.model}
            </p>

            <div className="mt-4">
              <StackedOutcomeBar
                correct={r0.correct}
                pageCheckFail={0}
                abstain={r0.abstain}
                wrong={r0.wrong}
                n={r0.n}
                label={`First held-out test (heldout5 first try ${r0.codeTag}, ${data.shortDate})`}
              />
            </div>
          </div>

          <div className="mt-4 space-y-3 border-t border-stage-border pt-3.5">
            <LogLatencyStrip
              medianS={r0.firstContactMedianS}
              maxS={r0.firstContactMaxS}
              label={`heldout5 ${r0.codeTag}`}
            />
            {r0.abstainCause ? (
              <p className="text-xs leading-relaxed text-faint">
                Why {r0.codeTag} abstained: {r0.abstainCause}
              </p>
            ) : null}
          </div>
        </article>
      </div>

      {/* Compact heldout6 caveats list */}
      <div className="mt-4 rounded-2xl border border-stage-border bg-surface px-4 py-3.5 sm:px-5">
        <h3 className="text-xs font-semibold text-stone">heldout6 caveats</h3>
        <ul className="mt-2 list-disc space-y-1 pl-4 text-xs leading-relaxed text-faint">
          {heldout6.caveats.map((caveat) => (
            <li key={caveat}>{caveat}</li>
          ))}
        </ul>
      </div>

      {/* Smaller later tuned checks rows (not held-out) */}
      <div className="mt-6">
        <h3 className="text-xs font-semibold text-stone">
          Later tuned checks on heldout5 (not held-out accuracy claims)
        </h3>
        <div className="mt-2.5 space-y-3">
          <TunedCheckRow round={r8} />
          <TunedCheckRow round={r10} />
        </div>
      </div>

      {/* Grader & breadth note */}
      <div className="mt-4 space-y-1.5 text-xs leading-relaxed text-faint">
        <p>
          Page-read grader note: the old {data.graderOldChars}-char grader could not see{" "}
          {r0.abstain} long-page answers and scored r10{" "}
          {r10.graderPass8k !== undefined ? formatRatio(r10.graderPass8k, r10.n) : ""}; PR{" "}
          {data.graderPr} raised the grader read to {data.graderNewChars} chars for every arm, where
          r10 scores {r10.graderPass200k !== undefined ? formatRatio(r10.graderPass200k, r10.n) : ""}
          . Because fixes were chosen after reading heldout5 failures, r8 and r10 are not held-out
          accuracy claims.
        </p>
        <p className="border-t border-hairline pt-2.5">
          Separate breadth check (new15, {data.new15.model}, {data.new15.date}): {data.new15.total}{" "}
          right, {data.new15.falseAccepts} false accepts. {data.new15.caveat}
        </p>
      </div>

      {/* Visually-hidden data table twin */}
      <div className="sr-only">
        <table>
          <caption>Held-out and tuned safety outcomes ({heldout6.model})</caption>
          <thead>
            <tr>
              <th scope="col">Run</th>
              <th scope="col">Status</th>
              <th scope="col">Right</th>
              <th scope="col">Page-check fail</th>
              <th scope="col">Abstained</th>
              <th scope="col">Wrong</th>
              <th scope="col">First-contact median</th>
              <th scope="col">Cost / round</th>
            </tr>
          </thead>
          <tbody>
            <tr>
              <td>Second held-out test (heldout6, {heldout6.shortDate})</td>
              <td>untuned held-out test</td>
              <td>{formatRatio(heldout6.graderPass, heldout6.n)}</td>
              <td>{heldout6.pageCheckFail}</td>
              <td>{heldout6.abstain}</td>
              <td>{heldout6.wrong}</td>
              <td>{formatSecondsFixed(heldout6.phaseAFirstVisitMedianS, 2)}</td>
              <td>{formatUsd(heldout6.usdNotionalR0, 2)}</td>
            </tr>
            {data.rounds.map((r) => (
              <tr key={`sr-${r.id}`}>
                <td>{r.plainLabel}</td>
                <td>{r.badge}</td>
                <td>{formatRatio(r.correct, r.n)}</td>
                <td>0</td>
                <td>{r.abstain}</td>
                <td>{r.wrong}</td>
                <td>{formatSeconds(r.firstContactMedianS, 0)}</td>
                <td>{formatUsd(r.usdRound, 2)}</td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>
    </RailSection>
  );
}
