import type { Metadata } from "next";
import { Eli, SiteFooter, SiteHeader } from "../chrome";
import { BaselineTable, FailureTable, LadderTable, ParallelTable, ReplayTable, TipLayer } from "../charts";
import { LADDER, PARALLEL, REPLAY, ROWS } from "@/data/atlas";

export const metadata: Metadata = {
  title: "Atlas — evidence",
  description: "Every failed row, with its cause, plus the summary tables behind the Atlas scoreboard.",
};

export default function EvidencePage() {
  const ext = ROWS.failures.filter((f) => f.external).length;
  return (
    <TipLayer>
      <div className="wrap">
        <SiteHeader current="evidence" />
        <main className="hero">
          <h1>Every failure, with its cause.</h1>
          <p className="dek">
            {ROWS.failures.length} failed rows across both runs. {ext} were external: the site was down or blocked the browser. These are excluded from the
            pass rate but kept here. The rest were our fault.
          </p>
          <Eli>
            <p>
              This page is the receipts. Every time the robot failed, it&apos;s listed here with the reason. A failure is <b>external</b> when it wasn&apos;t the
              robot&apos;s fault: the website was down, or it put up an &ldquo;are you a robot?&rdquo; wall. That&apos;s like a test question being cancelled
              because the school printer broke. We don&apos;t count those against Atlas, but we don&apos;t hide them either.
            </p>
          </Eli>

          <section className="panel" style={{ margin: "24px 0 16px" }} aria-labelledby="fail-h">
            <div className="phead">
              <div>
                <h2 id="fail-h">Failed rows</h2>
                <p className="sub">Sources: {ROWS.source.sol} (gpt-6.1-sol) and {ROWS.source.n15} (claude-opus).</p>
              </div>
            </div>
            <FailureTable rows={ROWS.failures} />
          </section>

          <section className="panel" style={{ marginBottom: 16 }} aria-labelledby="base-h">
            <h2 id="base-h">Baselines on the dev3 task set</h2>
            <p className="sub" style={{ marginBottom: 12 }}>
              All arms ran gpt-6.1-sol at medium effort. browser_use and Atlas ran the same 40 tasks; the no-map baseline completed 66 of 80 runs across
              33 of 40 unique tasks (all 4 SPA and 3 of 4 title tasks missing; 11 skipped by the org spend limit and 3 runtime errors). Sources: {ROWS.source.bu},{" "}
              {ROWS.source.nomap}, {ROWS.source.sol}.
            </p>
            <Eli>
              <p>
                Each <b>arm</b> is one way of answering the questions, and every arm uses the same AI brain. <b>Wrong</b> counts the times it gave an answer and
                the answer was wrong, which is worse than giving up. <b>$ / task</b> is how much the AI brain cost per question, on average. The no-map runner
                could not finish every kind of question, so its score covers fewer tasks than the others.
              </p>
            </Eli>
            <BaselineTable rows={ROWS.baselines} />
          </section>

          <div className="grid">
            <section className="panel c7" aria-labelledby="lad-h">
              <h2 id="lad-h">Reuse ladder</h2>
              <p className="sub" style={{ marginBottom: 12 }}>
                dev3, gpt-6.1-sol, all fixes, on pre-mapped sites. Pass excludes external rows; first-write numbers exclude one-time mapping. Source: {ROWS.source.sol}.
              </p>
              <LadderTable rows={LADDER} />
            </section>
            <section className="panel c5" aria-labelledby="rp-h">
              <h2 id="rp-h">Replay runtimes</h2>
              <p className="sub" style={{ marginBottom: 12 }}>
                70/70 zero-call replays correct in each runtime; 4/74 candidates needed a model and were excluded. Source: {ROWS.source.replay}.
              </p>
              <ReplayTable rows={REPLAY} />
            </section>
          </div>

          <section className="panel" aria-labelledby="pb-h">
            <h2 id="pb-h">Batching</h2>
            <p className="sub" style={{ marginBottom: 12 }}>
              4 workers, at most 2 per site. The replay workload is 212 rows: 106 tasks × 2 rounds (188 zero-call + 24 fallback/timeout), and its wall times
              sum both rounds. The full bench combines batching, warm workers, speculation, batch matching and wider HTTP replay. Fast passed 131/151 and sequential passed 132/151; 3 rows differed in grade. With one run per configuration, the cause is unknown. Sources: {ROWS.source.parallel}, {ROWS.source.parallel_replay},{" "}
              {ROWS.source.parallel_paid}, {ROWS.source.full_bench}.
            </p>
            <ParallelTable rows={PARALLEL} />
          </section>
        </main>
        <SiteFooter />
      </div>
    </TipLayer>
  );
}
