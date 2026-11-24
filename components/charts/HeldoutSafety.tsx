import type { AtlasStats, Heldout6Data } from "@/lib/stats";
import { formatRatio, formatSecondsFixed } from "@/lib/format";
import { RailSection } from "../Rail";

interface HeldoutSafetyProps {
  data: AtlasStats["heldout5"];
  heldout6: Heldout6Data;
}

interface StackedOutcomeBarProps {
  correct: number;
  pageCheckFail: number;
  abstain: number;
  wrong: number;
  n: number;
  label: string;
}

function StackedOutcomeBar({
  correct,
  pageCheckFail,
  abstain,
  wrong,
  n,
  label,
}: StackedOutcomeBarProps) {
  const correctPct = (correct / n) * 100;
  const pageFailPct = (pageCheckFail / n) * 100;
  const abstainPct = (abstain / n) * 100;

  const ariaSummary = `${label}: ${correct} of ${n} right, ${pageCheckFail} wrong-page fails, ${abstain} abstained, ${wrong} wrong answer texts`;

  return (
    <div role="img" aria-label={ariaSummary}>
      <div className="flex items-center gap-2.5">
        <div className="flex h-6 min-w-0 flex-1 overflow-hidden rounded-md border border-stage-border bg-bg">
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

        <div className="font-data flex shrink-0 items-center gap-1.5 text-xs font-medium text-sage">
          <span>{wrong} wrong</span>
        </div>
      </div>

      <p className="font-data mt-2 text-xs text-warm-ink">
        {formatRatio(correct, n)} right
        {pageCheckFail > 0 ? ` · ${pageCheckFail} right text, wrong page (fail)` : ""}
        {abstain > 0 ? ` · ${abstain} abstained` : ""}
        {` · ${wrong} wrong`}
      </p>
    </div>
  );
}

export function HeldoutSafety({ data, heldout6 }: HeldoutSafetyProps) {
  const r0 = data.rounds[0];
  const totalWrong = heldout6.wrong + r0.wrong;
  const totalRuns = heldout6.n + r0.n;
  const totalSites = heldout6.sites + data.siteCount;

  return (
    <RailSection id="safety">
      <div className="max-w-[68ch]">
        <h2 className="d8-section-h2">
          On sites it had never seen, zero wrong answer texts.
        </h2>
        <p className="mt-3 text-base text-stone">
          Across {totalRuns} untuned held-out runs on {totalSites} never-seen websites, Atlas
          produced {totalWrong} wrong answer texts: {formatRatio(heldout6.graderPass, heldout6.n)} (
          {heldout6.pct}%) official pass on the newest set ({formatRatio(heldout6.labelExact, heldout6.n)}{" "}
          matched the exact answer text; {heldout6.pageCheckFail} ended on a different page than the
          grader requires and are counted as fails and false accepts, {heldout6.abstain} abstained)
          and {formatRatio(r0.correct, r0.n)} ({r0.pct}%) on the first set ({r0.abstain} abstained).
        </p>
      </div>

      {/* Legend */}
      <div className="mt-6 flex flex-wrap items-center gap-x-5 gap-y-2 font-data text-xs text-faint">
        <span className="inline-flex items-center gap-2">
          <span className="inline-block h-3 w-3.5 rounded-sm bg-sage" aria-hidden="true" />
          verified right
        </span>
        <span className="inline-flex items-center gap-2">
          <span className="pagefail-swatch" aria-hidden="true" />
          right text, different page (counted as fail)
        </span>
        <span className="inline-flex items-center gap-2">
          <span className="abstain-swatch" aria-hidden="true" />
          abstained (refused to guess)
        </span>
      </div>

      {/* Two untuned held-out runs side by side */}
      <div className="mt-4 grid grid-cols-1 gap-4 lg:grid-cols-2">
        {/* Newest untuned held-out */}
        <article className="d8-stage flex flex-col justify-between border-sage/35 p-5 sm:p-6">
          <div>
            <div className="flex flex-wrap items-center justify-between gap-2">
              <span className="font-data rounded-full border border-sage/40 bg-surface px-2.5 py-1 text-[11px] leading-none text-sage">
                untuned held-out · newest
              </span>
              <span className="font-data text-xs text-faint">
                {heldout6.shortDate} · {heldout6.model}
              </span>
            </div>

            <h3 className="mt-3 text-[15px] font-semibold leading-snug text-warm-ink">
              {formatRatio(heldout6.graderPass, heldout6.n)} ({heldout6.pct}%) official pass across{" "}
              {heldout6.sites} unseen sites
            </h3>
            <p className="mt-1 text-xs text-faint">
              {formatRatio(heldout6.labelExact, heldout6.n)} matched the expected answer text;{" "}
              {heldout6.pageCheckFail} ended on a different URL than the grader requires (counted as
              fails and false accepts).
            </p>

            <div className="mt-4">
              <StackedOutcomeBar
                correct={heldout6.graderPass}
                pageCheckFail={heldout6.pageCheckFail}
                abstain={heldout6.abstain}
                wrong={heldout6.wrong}
                n={heldout6.n}
                label={`Newest untuned held-out (${heldout6.shortDate})`}
              />
            </div>
          </div>

          <dl className="mt-5 space-y-2 border-t border-stage-border pt-3.5 text-xs">
            <div className="flex flex-wrap justify-between gap-x-3 gap-y-0.5">
              <dt className="text-faint">Sites passed cleanly</dt>
              <dd className="font-data m-0 text-warm-ink">
                {formatRatio(heldout6.sitesAllVariantsPassed, heldout6.sites)} sites passed every
                variant
              </dd>
            </div>
            <div className="flex flex-wrap justify-between gap-x-3 gap-y-0.5">
              <dt className="text-faint">First visit (incl. 0-model crawl)</dt>
              <dd className="font-data m-0 text-warm-ink">
                {formatSecondsFixed(heldout6.phaseAFirstVisitMedianS, 2)} median
              </dd>
            </div>
            <div className="flex flex-wrap justify-between gap-x-3 gap-y-0.5">
              <dt className="text-faint">Warm replay (of passing tasks)</dt>
              <dd className="font-data m-0 text-copper-soft">
                {formatRatio(heldout6.warmPass, heldout6.warmN)} ·{" "}
                {formatSecondsFixed(heldout6.warmMedianS, 2)} median (
                {formatRatio(heldout6.warmZeroCallCount, heldout6.warmN)} at 0 calls,{" "}
                {formatSecondsFixed(heldout6.warmZeroCallMedianS, 3)})
              </dd>
            </div>
          </dl>
        </article>

        {/* First untuned held-out */}
        <article className="d8-stage flex flex-col justify-between border-sage/35 p-5 sm:p-6">
          <div>
            <div className="flex flex-wrap items-center justify-between gap-2">
              <span className="font-data rounded-full border border-sage/40 bg-surface px-2.5 py-1 text-[11px] leading-none text-sage">
                untuned held-out
              </span>
              <span className="font-data text-xs text-faint">
                {data.shortDate} · {data.model}
              </span>
            </div>

            <h3 className="mt-3 text-[15px] font-semibold leading-snug text-warm-ink">
              {formatRatio(r0.correct, r0.n)} ({r0.pct}%) right across {data.siteCount} unseen sites
            </h3>
            <p className="mt-1 text-xs text-faint">
              Single untuned first pass with an empty store: {r0.abstain} safe abstentions on long
              pages, {r0.wrong} wrong answers.
            </p>

            <div className="mt-4">
              <StackedOutcomeBar
                correct={r0.correct}
                pageCheckFail={0}
                abstain={r0.abstain}
                wrong={r0.wrong}
                n={r0.n}
                label={`First untuned held-out (${data.shortDate})`}
              />
            </div>
          </div>

          <dl className="mt-5 space-y-2 border-t border-stage-border pt-3.5 text-xs">
            <div className="flex flex-wrap justify-between gap-x-3 gap-y-0.5">
              <dt className="text-faint">Wrong answers</dt>
              <dd className="font-data m-0 text-sage">{r0.wrong} hallucinations</dd>
            </div>
            <div className="flex flex-wrap justify-between gap-x-3 gap-y-0.5">
              <dt className="text-faint">Why {r0.abstain} tasks abstained</dt>
              <dd className="m-0 text-stone">
                Correct values sat past the old page-read limit; Atlas refused to guess
              </dd>
            </div>
          </dl>
        </article>
      </div>

      {/* Compact breadth check strip */}
      <div className="mt-4 flex flex-wrap items-center justify-between gap-3 rounded-2xl border border-stage-border bg-surface px-5 py-3.5 text-xs">
        <div className="max-w-[74ch] text-stone">
          <span className="font-semibold text-warm-ink">Separate site-type breadth check:</span>{" "}
          {data.new15.total} right with {data.new15.falseAccepts} false accepts across logins, SPAs,
          infinite scroll, and cookie banners (chosen sites, breadth check — not a held-out accuracy
          claim).
        </div>
        <span className="font-data shrink-0 text-[11px] text-faint">
          {data.new15.model} · {data.new15.date}
        </span>
      </div>

      {/* Visually-hidden data table twin */}
      <div className="sr-only">
        <table>
          <caption>Untuned held-out safety outcomes</caption>
          <thead>
            <tr>
              <th scope="col">Benchmark</th>
              <th scope="col">Right</th>
              <th scope="col">Wrong-page fail</th>
              <th scope="col">Abstained</th>
              <th scope="col">Wrong answer texts</th>
            </tr>
          </thead>
          <tbody>
            <tr>
              <td>Newest untuned held-out ({heldout6.shortDate})</td>
              <td>{formatRatio(heldout6.graderPass, heldout6.n)}</td>
              <td>{heldout6.pageCheckFail}</td>
              <td>{heldout6.abstain}</td>
              <td>{heldout6.wrong}</td>
            </tr>
            <tr>
              <td>First untuned held-out ({data.shortDate})</td>
              <td>{formatRatio(r0.correct, r0.n)}</td>
              <td>0</td>
              <td>{r0.abstain}</td>
              <td>{r0.wrong}</td>
            </tr>
          </tbody>
        </table>
      </div>
    </RailSection>
  );
}
