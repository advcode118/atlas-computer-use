import Link from "next/link";
import { MapGraphic } from "./map-graphic";
import { SectionMark, SiteFooter, SiteHeader } from "./chrome";
import {
  BASELINE_STILL_WINS,
  HEAL_DEMO,
  HERO,
  PARALLEL,
  PHASES,
  PIPELINE,
  REPLAY,
  REPO,
  SCOREBOARD,
  TIMELINE,
} from "@/data/atlas";

export default function HomePage() {
  return (
    <>
      <SiteHeader />
      <main className="overflow-x-clip">
        {/* ─────────── hero ─────────── */}
        <section className="mx-auto grid max-w-6xl gap-10 px-5 pt-14 pb-16 sm:px-8 sm:pt-20 lg:grid-cols-[minmax(0,1.05fr)_minmax(0,1fr)] lg:items-center">
          <div>
            <p className="font-mono text-[11px] tracking-[0.22em] text-pulse">{HERO.kicker}</p>
            <h1 className="mt-5 font-display text-5xl leading-[1.02] font-bold tracking-[-0.01em] sm:text-6xl">
              {HERO.line1}
              <br />
              <span className="glow-neon text-neon">{HERO.line2}</span>
            </h1>
            <p className="mt-6 max-w-xl text-[15px] leading-relaxed text-dim">{HERO.dek}</p>
            <div className="mt-8 flex flex-wrap gap-3">
              <a
                href="#measured"
                className="edge-neon bg-neon/10 px-5 py-2.5 font-mono text-xs tracking-[0.08em] text-neon transition-colors hover:bg-neon/20"
              >
                the numbers
              </a>
              <a
                href={REPO}
                className="border border-line bg-panel px-5 py-2.5 font-mono text-xs tracking-[0.08em] text-dim transition-colors hover:border-pulse/50 hover:text-pulse"
              >
                github ↗
              </a>
            </div>
            <dl className="mt-12 grid grid-cols-2 gap-x-6 gap-y-7 border-t border-line pt-7 sm:grid-cols-4">
              {HERO.stats.map((s) => (
                <div key={s.label}>
                  <dt className="sr-only">{s.label}</dt>
                  <dd className="glow-neon font-display text-2xl font-bold text-neon sm:text-[1.7rem]">
                    {s.value}
                  </dd>
                  <dd className="mt-1.5 text-[10.5px] leading-snug text-dim">{s.label}</dd>
                </div>
              ))}
            </dl>
          </div>
          <div className="lg:pt-4">
            <MapGraphic />
          </div>
        </section>

        {/* ─────────── pivot note ─────────── */}
        <section className="border-y border-line bg-panel/60">
          <div className="mx-auto flex max-w-6xl flex-wrap items-baseline gap-x-6 gap-y-2 px-5 py-5 sm:px-8">
            <p className="font-mono text-[11px] tracking-[0.2em] text-amber">pivot</p>
            <p className="max-w-3xl text-[13px] leading-relaxed text-dim">
              This repo moved on from the script_first cascade. That arm is retired; the product is Atlas.
              What survived: the same grader, the same dev3 set, and the rule that a number on this page
              was measured or it doesn&apos;t run.
            </p>
          </div>
        </section>

        {/* ─────────── pipeline ─────────── */}
        <section id="pipeline" aria-labelledby="pipeline-title" className="mx-auto max-w-6xl px-5 py-16 sm:px-8 sm:py-24">
          <SectionMark>pipeline</SectionMark>
          <h2 id="pipeline-title" className="mt-5 max-w-[20ch] font-display text-4xl leading-[1.05] font-bold tracking-[-0.01em] sm:text-5xl">
            The model only names things. Code checks.
          </h2>
          <p className="mt-5 max-w-2xl text-[15px] leading-relaxed text-dim">
            Selectors, connectors, URL patterns and fingerprints come from the browser and from code.
            Models name templates and plan tasks — and every pick is re-verified on a held-out page the
            model never saw.
          </p>
          <div className="mt-12 grid gap-6 lg:grid-cols-3">
            {PIPELINE.map((panel) => (
              <article
                key={panel.id}
                className={panel.id === "task" ? "edge-neon bg-panel p-6" : "border border-line bg-panel/70 p-6"}
              >
                <div className="flex items-baseline justify-between gap-3">
                  <h3 className={`font-display text-xl font-semibold ${panel.id === "task" ? "text-neon" : "text-ink"}`}>
                    {panel.title}
                  </h3>
                  <p className={`shrink-0 font-mono text-[10.5px] ${panel.id === "task" ? "text-neon" : "text-pulse"}`}>
                    {panel.price}
                  </p>
                </div>
                <p className="mt-3 text-[12px] leading-relaxed text-dim">{panel.intro}</p>
                <ol className="mt-5 space-y-4">
                  {panel.steps.map((step) => (
                    <li key={step.n} className="grid grid-cols-[4.5rem_minmax(0,1fr)] gap-3">
                      <span className={`pt-px font-mono text-[11px] ${panel.id === "drift" ? "text-pulse" : "text-neon/80"}`}>
                        {step.n}
                      </span>
                      <span className="text-[12.5px] leading-relaxed text-ink/85">{step.body}</span>
                    </li>
                  ))}
                </ol>
              </article>
            ))}
          </div>
        </section>

        {/* ─────────── measured ─────────── */}
        <section id="measured" aria-labelledby="measured-title" className="border-t border-line bg-panel/40">
          <div className="mx-auto max-w-6xl px-5 py-16 sm:px-8 sm:py-24">
            <div className="flex flex-wrap items-end justify-between gap-4">
              <div>
                <SectionMark>measured</SectionMark>
                <h2 id="measured-title" className="mt-5 max-w-[18ch] font-display text-4xl leading-[1.05] font-bold tracking-[-0.01em] sm:text-5xl">
                  What the runs actually say.
                </h2>
              </div>
              <Link href="/evidence" className="font-mono text-[11px] tracking-[0.1em] text-pulse hover:text-neon">
                full tables on /evidence ↗
              </Link>
            </div>
            <p className="mt-5 max-w-3xl text-[13px] leading-relaxed text-dim">{SCOREBOARD.caption}</p>

            <div className="mt-8 overflow-x-auto border border-line bg-void/60">
              <table className="w-full min-w-[54rem] border-collapse font-mono text-[11.5px]">
                <thead>
                  <tr className="border-b border-line text-left text-[10px] tracking-[0.14em] text-dim">
                    {SCOREBOARD.cols.map((col) => (
                      <th key={col} className="px-4 py-3 font-medium">{col}</th>
                    ))}
                  </tr>
                </thead>
                <tbody>
                  {SCOREBOARD.rows.map((row, i) => (
                    <tr
                      key={i}
                      className={`border-b border-line/60 align-top ${row.ours ? "text-neon/90" : "text-dim"}`}
                    >
                      <td className="px-4 py-3">
                        {row.arm}
                        {row.note ? <span className="mt-1 block text-[10px] text-dim/80">{row.note}</span> : null}
                      </td>
                      <td className="px-4 py-3">{row.model}</td>
                      <td className="px-4 py-3 font-medium">{row.pass}</td>
                      <td className="px-4 py-3">{row.median}</td>
                      <td className="px-4 py-3">{row.p90}</td>
                      <td className="px-4 py-3">{row.cost}</td>
                      <td className="px-4 py-3">{row.calls}</td>
                      <td className="px-4 py-3">{row.fa}</td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
            <ul className="mt-4 space-y-1.5">
              {SCOREBOARD.footnotes.map((note) => (
                <li key={note} className="max-w-3xl text-[11px] leading-relaxed text-dim/80">
                  · {note}
                </li>
              ))}
            </ul>

            {/* reuse ladder */}
            <div className="mt-14 grid gap-10 lg:grid-cols-[minmax(0,1.2fr)_minmax(0,1fr)]">
              <div>
                <h3 className="font-display text-2xl font-semibold">Asked twice, the second ask is near-free.</h3>
                <p className="mt-3 max-w-xl text-[12.5px] leading-relaxed text-dim">{PHASES.caption}</p>
                <div className="mt-6 space-y-3">
                  {PHASES.rows.map((row) => {
                    const median = parseFloat(row[2]);
                    const width = Math.max((median / 15) * 100, 4);
                    return (
                      <div key={row[0]} className="grid grid-cols-[7.5rem_minmax(0,1fr)_8rem] items-center gap-3">
                        <span className="font-mono text-[10.5px] text-dim">{row[0]}</span>
                        <div className="h-5 border border-line/70 bg-panel/60">
                          <div
                            className="h-full bg-neon/80 shadow-[0_0_12px_rgba(61,255,162,0.35)]"
                            style={{ width: `${width}%` }}
                          />
                        </div>
                        <span className="font-mono text-[10.5px] text-neon">
                          {row[2]}s · {row[4]} calls
                        </span>
                      </div>
                    );
                  })}
                </div>
                <p className="mt-3 text-[10.5px] text-dim/80">{PHASES.note}</p>
              </div>
              <div className="space-y-6">
                <div className="border border-line bg-panel/60 p-5">
                  <p className="font-mono text-[10.5px] tracking-[0.16em] text-pulse">replay bench · 0 calls</p>
                  <p className="mt-3 font-display text-3xl font-bold text-ink">
                    0.73<span className="text-lg text-dim">s median</span>
                  </p>
                  <p className="mt-2 text-[11.5px] leading-relaxed text-dim">
                    Warm worker + HTTP replay, 70/70 pass, p90 3.58 s. Same answers and grades as the old
                    runtime on 74/74 paired rows. Cold start: 2.09 s median.
                  </p>
                </div>
                <div className="border border-line bg-panel/60 p-5">
                  <p className="font-mono text-[10.5px] tracking-[0.16em] text-pulse">batch runner · 4 workers</p>
                  <p className="mt-3 font-display text-3xl font-bold text-ink">
                    3.3<span className="text-lg text-dim">× wall time</span>
                  </p>
                  <p className="mt-2 text-[11.5px] leading-relaxed text-dim">
                    Full A–D bench: 795 s vs 2630 s sequential, equal accuracy (131 vs 132 of 151), 0 false
                    accepts. Reuse-aware waves: one leader writes, followers reuse — 30% fewer calls than
                    naive parallelism.
                  </p>
                </div>
              </div>
            </div>
          </div>
        </section>

        {/* ─────────── heal ─────────── */}
        <section id="heal" aria-labelledby="heal-title" className="mx-auto max-w-6xl px-5 py-16 sm:px-8 sm:py-24">
          <SectionMark tone="amber">staleness → heal → rollback</SectionMark>
          <h2 id="heal-title" className="mt-5 max-w-[22ch] font-display text-4xl leading-[1.05] font-bold tracking-[-0.01em] sm:text-5xl">
            {HEAL_DEMO.title}
          </h2>
          <ol className="mt-10 divide-y divide-line border-y border-line">
            {HEAL_DEMO.steps.map((step) => (
              <li key={step.k} className="grid gap-2 py-5 sm:grid-cols-[8rem_minmax(0,1fr)] sm:gap-8">
                <span className="font-mono text-[11px] tracking-[0.14em] text-amber uppercase">{step.k}</span>
                <span className="max-w-3xl text-[13px] leading-relaxed text-ink/85">{step.body}</span>
              </li>
            ))}
          </ol>
          <p className="mt-4 max-w-3xl text-[11px] leading-relaxed text-dim/80">
            Selector-level change only — a real redesign also moves URLs and flows. Mapping is read-only;
            an expired login reports <span className="text-amber">auth_expired</span> instead of healing.
          </p>
        </section>

        {/* ─────────── honest ─────────── */}
        <section id="honest" aria-labelledby="honest-title" className="border-t-2 border-flare/50 bg-panel/40">
          <div className="mx-auto max-w-6xl px-5 py-16 sm:px-8 sm:py-24">
            <SectionMark tone="flare">where it loses</SectionMark>
            <h2 id="honest-title" className="mt-5 max-w-[20ch] font-display text-4xl leading-[1.05] font-bold tracking-[-0.01em] sm:text-5xl">
              The baseline still wins some fights.
            </h2>
            <div className="mt-12 grid gap-8 md:grid-cols-2">
              {BASELINE_STILL_WINS.map((item) => (
                <article key={item.title} className="border border-flare/25 bg-void/50 p-6">
                  <h3 className="font-display text-lg font-semibold text-flare">{item.title}</h3>
                  <p className="mt-3 text-[12.5px] leading-relaxed text-dim">{item.body}</p>
                </article>
              ))}
            </div>
          </div>
        </section>

        {/* ─────────── log ─────────── */}
        <section id="log" aria-labelledby="log-title" className="mx-auto max-w-6xl px-5 py-16 sm:px-8 sm:py-24">
          <SectionMark>the log · 19–21 nov 2026</SectionMark>
          <h2 id="log-title" className="mt-5 max-w-[18ch] font-display text-4xl leading-[1.05] font-bold tracking-[-0.01em] sm:text-5xl">
            Three days, one pivot.
          </h2>
          <ol className="mt-12">
            {TIMELINE.map((item, i) => (
              <li key={item.when} className="relative grid gap-2 border-l border-line pb-10 pl-8 last:pb-0 sm:grid-cols-[11rem_minmax(0,1fr)] sm:gap-8">
                <span
                  aria-hidden
                  className={`absolute top-1 -left-[5px] size-2.5 rounded-full ${
                    i === TIMELINE.length - 1
                      ? "bg-amber shadow-[0_0_8px_rgba(255,179,56,0.9)]"
                      : "bg-pulse shadow-[0_0_8px_rgba(57,225,255,0.8)]"
                  }`}
                />
                <span className="font-mono text-[11px] tracking-[0.1em] text-pulse">{item.when}</span>
                <span className="max-w-3xl text-[13px] leading-relaxed text-dim">{item.what}</span>
              </li>
            ))}
          </ol>
        </section>
      </main>
      <SiteFooter />
    </>
  );
}
