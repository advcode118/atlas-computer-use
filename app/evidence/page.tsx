import type { Metadata } from "next";
import { SectionMark, SiteFooter, SiteHeader } from "../chrome";
import {
  BOOKS_WIKI,
  FAILURES,
  MAPPING,
  PARALLEL,
  PHASES,
  REPLAY,
  SCOREBOARD,
} from "@/data/atlas";

export const metadata: Metadata = {
  title: "Evidence — Atlas",
  description:
    "The full measured tables behind the Atlas numbers: dev3 arms, reuse phases, replay and parallel benches, per-site mapping costs, and the failure taxonomy.",
};

function Table({ cols, rows, mono = true }: { cols: string[]; rows: string[][]; mono?: boolean }) {
  return (
    <div className="mt-6 overflow-x-auto border border-line bg-void/60">
      <table className={`w-full min-w-[40rem] border-collapse ${mono ? "font-mono" : ""} text-[11.5px]`}>
        <thead>
          <tr className="border-b border-line text-left text-[10px] tracking-[0.14em] text-dim">
            {cols.map((col) => (
              <th key={col} className="px-4 py-3 font-medium">{col}</th>
            ))}
          </tr>
        </thead>
        <tbody>
          {rows.map((row, i) => (
            <tr key={i} className="border-b border-line/60 text-ink/85 last:border-0">
              {row.map((cell, j) => (
                <td key={j} className={`px-4 py-3 align-top ${j === 0 ? "text-dim" : ""}`}>{cell}</td>
              ))}
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  );
}

export default function EvidencePage() {
  return (
    <>
      <SiteHeader />
      <main className="mx-auto max-w-6xl px-5 py-14 sm:px-8 sm:py-20">
        <SectionMark>evidence</SectionMark>
        <h1 className="mt-5 max-w-[16ch] font-display text-5xl leading-[1.02] font-bold tracking-[-0.01em] sm:text-6xl">
          Every number, with its caveat.
        </h1>
        <p className="mt-6 max-w-2xl text-[15px] leading-relaxed text-dim">
          All tables are from <span className="text-ink">atlas/LOG.md</span> and{" "}
          <span className="text-ink">atlas/eval/results/*.md</span> in the repo. Rows that never ran —
          quota refusals, site outages — are excluded everywhere, never counted as failures.
        </p>

        {/* dev3 scoreboard */}
        <section className="mt-16" aria-labelledby="t-dev3">
          <h2 id="t-dev3" className="font-display text-2xl font-semibold text-neon">
            dev3 arms
          </h2>
          <p className="mt-2 max-w-2xl text-[12px] leading-relaxed text-dim">{SCOREBOARD.caption}</p>
          <Table
            cols={SCOREBOARD.cols}
            rows={SCOREBOARD.rows.map((r) => [r.arm, r.model, r.pass, r.median, r.p90, r.cost, r.calls, r.fa])}
          />
          <ul className="mt-4 space-y-1.5">
            {SCOREBOARD.footnotes.map((note) => (
              <li key={note} className="max-w-3xl text-[11px] leading-relaxed text-dim/80">· {note}</li>
            ))}
          </ul>
        </section>

        {/* phases */}
        <section className="mt-16" aria-labelledby="t-phases">
          <h2 id="t-phases" className="font-display text-2xl font-semibold text-neon">
            reuse phases A–D
          </h2>
          <p className="mt-2 max-w-2xl text-[12px] leading-relaxed text-dim">{PHASES.caption}</p>
          <Table cols={PHASES.cols} rows={PHASES.rows} />
          <p className="mt-3 text-[11px] text-dim/80">{PHASES.note}</p>
        </section>

        {/* replay + parallel */}
        <section className="mt-16 grid gap-12 lg:grid-cols-2" aria-label="speed benches">
          <div>
            <h2 className="font-display text-2xl font-semibold text-neon">replay bench</h2>
            <Table cols={REPLAY.cols} rows={REPLAY.rows} />
            <p className="mt-3 text-[11px] leading-relaxed text-dim/80">{REPLAY.note}</p>
          </div>
          <div>
            <h2 className="font-display text-2xl font-semibold text-neon">parallel bench</h2>
            <p className="mt-2 text-[12px] leading-relaxed text-dim">{PARALLEL.caption}</p>
            <div className="mt-6 space-y-3">
              {PARALLEL.rows.map((row) => (
                <div key={row.what} className="grid gap-1 border border-line bg-void/50 p-4 sm:grid-cols-[9rem_minmax(0,1fr)] sm:gap-4">
                  <p className="font-mono text-[10.5px] leading-relaxed text-dim">{row.what}</p>
                  <div className="font-mono text-[11px] leading-relaxed">
                    <p><span className="text-dim">seq&nbsp;&nbsp;</span><span className="text-ink/80">{row.seq}</span></p>
                    <p><span className="text-dim">fast&nbsp;</span><span className="text-neon">{row.fast}</span></p>
                    <p className="text-[10px] text-dim/80">{row.same}</p>
                  </div>
                </div>
              ))}
            </div>
          </div>
        </section>

        {/* books/wiki + mapping */}
        <section className="mt-16" aria-labelledby="t-main">
          <h2 id="t-main" className="font-display text-2xl font-semibold text-neon">
            books + wikipedia main eval
          </h2>
          <p className="mt-2 max-w-2xl text-[12px] leading-relaxed text-dim">
            12 books tasks + 6 graded wiki tasks × 3 models × 2 reps. Maps built beforehand
            (books $0.024, wikipedia $0.11 one-time).
          </p>
          <Table cols={BOOKS_WIKI.cols} rows={BOOKS_WIKI.rows} />
          <p className="mt-3 max-w-3xl text-[11px] leading-relaxed text-dim/80">{BOOKS_WIKI.note}</p>
        </section>

        <section className="mt-16" aria-labelledby="t-mapping">
          <h2 id="t-mapping" className="font-display text-2xl font-semibold text-neon">
            one-time mapping cost per site
          </h2>
          <p className="mt-2 max-w-2xl text-[12px] leading-relaxed text-dim">{MAPPING.total} Crawl up to ~60 pages per site, gpt-6.1-sol labellers.</p>
          <Table cols={MAPPING.cols} rows={MAPPING.rows} />
          <p className="mt-3 max-w-3xl text-[11px] leading-relaxed text-dim/80">{MAPPING.note}</p>
        </section>

        {/* failures */}
        <section className="mt-16" aria-labelledby="t-failures">
          <SectionMark tone="flare">failure taxonomy</SectionMark>
          <h2 id="t-failures" className="mt-4 font-display text-2xl font-semibold text-flare">
            51 failed rows, all abstentions
          </h2>
          <Table cols={FAILURES.cols} rows={FAILURES.rows} />
          <p className="mt-3 max-w-3xl text-[11px] leading-relaxed text-dim/80">{FAILURES.note}</p>
        </section>
      </main>
      <SiteFooter />
    </>
  );
}
