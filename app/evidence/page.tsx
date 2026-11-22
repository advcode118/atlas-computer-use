import type { Metadata } from "next";
import { SiteFooter, SiteHeader } from "../chrome";
import { FailureTable, TipLayer } from "../charts";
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
            <h2 id="base-h">Baselines on the same 40 dev3 tasks</h2>
            <p className="sub" style={{ marginBottom: 12 }}>
              All arms ran gpt-6.1-sol at medium effort. Sources: {ROWS.source.bu}, {ROWS.source.nomap}, {ROWS.source.sol}.
            </p>
            <div className="tw">
              <table>
                <thead><tr><th>arm</th><th>pass</th><th>median s</th><th>mean s</th><th>p90 s</th><th>$ / task</th><th>wrong</th><th>notes</th></tr></thead>
                <tbody>
                  {ROWS.baselines.map((a) => (
                    <tr key={a.arm}>
                      <td>{a.label}</td><td>{a.pass}/{a.total}</td><td>{a.median}</td><td>{a.mean}</td><td>{a.p90}</td><td>${a.usd.toFixed(4)}</td><td>{a.wrong}</td>
                      <td className="wrapcell">{a.note}</td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          </section>

          <div className="grid">
            <section className="panel c7" aria-labelledby="lad-h">
              <h2 id="lad-h">Reuse ladder</h2>
              <p className="sub" style={{ marginBottom: 12 }}>dev3, gpt-6.1-sol, all fixes. Pass excludes external rows.</p>
              <div className="tw">
                <table>
                  <thead><tr><th>phase</th><th>pass</th><th>median s</th><th>p90 s</th><th>calls</th><th>$ / task</th><th>reused</th></tr></thead>
                  <tbody>
                    {LADDER.map((d) => (
                      <tr key={d.phase}><td>{d.phase}</td><td>{d.pass}</td><td>{d.median}</td><td>{d.p90}</td><td>{d.calls}</td><td>${d.usd.toFixed(4)}</td><td>{d.reused}</td></tr>
                    ))}
                  </tbody>
                </table>
              </div>
            </section>
            <section className="panel c5" aria-labelledby="rp-h">
              <h2 id="rp-h">Replay runtimes</h2>
              <p className="sub" style={{ marginBottom: 12 }}>70 exact replays, 0 model calls, 70/70 correct in each runtime.</p>
              <div className="tw">
                <table>
                  <thead><tr><th>runtime</th><th>median</th><th>mean</th><th>p90</th></tr></thead>
                  <tbody>
                    {REPLAY.map((d) => (
                      <tr key={d.runtime}><td>{d.runtime}</td><td>{d.median}</td><td>{d.mean}</td><td>{d.p90}</td></tr>
                    ))}
                  </tbody>
                </table>
              </div>
            </section>
          </div>

          <section className="panel" aria-labelledby="pb-h">
            <h2 id="pb-h">Batching</h2>
            <p className="sub" style={{ marginBottom: 12 }}>4 workers, at most 2 per site. One task writes the script first, and the rest reuse it.</p>
            <div className="tw">
              <table>
                <thead><tr><th>workload</th><th>sequential s</th><th>batch s</th><th>speedup</th></tr></thead>
                <tbody>
                  {PARALLEL.map((d) => (
                    <tr key={d.what}><td>{d.what}</td><td>{d.seq}</td><td>{d.batch}</td><td>{(d.seq / d.batch).toFixed(2)}×</td></tr>
                  ))}
                </tbody>
              </table>
            </div>
          </section>
        </main>
        <SiteFooter />
      </div>
    </TipLayer>
  );
}
