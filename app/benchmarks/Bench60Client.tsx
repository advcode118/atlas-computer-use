"use client";

import Link from "next/link";
import { HowItWorks } from "./Bench60Graphics";
import { ProductHeroCards, ProductSection, WhoSolvedWhat, buildProducts } from "./ProductSplit";
import type { Bench60Dataset } from "./bench60Types";

interface Props {
  data: Bench60Dataset;
}

export function Bench60Client({ data }: Props) {
  const products = buildProducts(data);
  const [atlas, compass] = products;
  const cached = data.compass_cached_plan_warm;

  return (
    <div className="d8-page">
      <header className="sticky top-0 z-30 border-b border-stage-border bg-[#100d0b]/90 backdrop-blur-md">
        <div className="mx-auto flex max-w-6xl items-center justify-between gap-4 px-5 py-3.5 sm:px-8">
          <div className="flex items-center gap-3">
            <Link href="/" className="text-sm font-semibold tracking-tight text-warm-ink hover:text-copper">
              Atlas &amp; Compass
            </Link>
            <span className="hidden rounded border border-stage-border bg-surface px-2 py-0.5 font-mono text-[11px] text-stone sm:inline-block">
              Bench 60 · {data.total_jobs} live runs
            </span>
          </div>
          <nav className="flex items-center gap-4 text-xs text-stone sm:gap-5">
            <a href="#atlas" className="font-semibold text-copper hover:underline">Atlas</a>
            <a href="#compass" className="font-semibold text-sage hover:underline">Compass</a>
            <a href="#impact" className="hidden hover:text-warm-ink sm:inline">What this means</a>
            <a href="#method" className="hidden hover:text-warm-ink sm:inline">Models</a>
          </nav>
        </div>
      </header>

      <main className="mx-auto flex max-w-6xl flex-col gap-14 px-5 py-12 sm:px-8 sm:py-16">
        <section className="flex flex-col gap-6">
          <div className="max-w-3xl">
            <p className="font-mono text-xs tracking-wide text-copper">
              60 LIVE WEB TASKS · 2 PRODUCTS · SAME MODEL FAMILY (CLAUDE 5.5) FOR EVERY AGENT
            </p>
            <h1 className="mt-3 text-4xl font-semibold tracking-tight text-warm-ink sm:text-6xl">
              Learn a website once. Replay it in under a second.
            </h1>
            <p className="mt-4 text-base leading-relaxed text-stone sm:text-lg">
              Most browser agents start from scratch every time. <strong className="text-copper">Atlas</strong> learns a single website on the first
              visit, then repeats the task in about half a second. <strong className="text-sage">Compass</strong> handles tasks that need several
              websites: a few seconds on repeat, or a third of a second when the whole plan is saved. Each product is scored only on its own tasks,
              against Browser-Use and Playwright MCP on those same tasks.
            </p>
          </div>
          <ProductHeroCards products={products} />
        </section>

        <section className="grid gap-4 lg:grid-cols-[3fr_2fr] [&>*]:min-w-0">
          <WhoSolvedWhat products={products} />
          <HowItWorks />
        </section>

        <ProductSection
          p={atlas}
          intro={`${atlas.tasks.length} tasks that each need one website: reading specs and tables, paging through shops, searching, clicking through apps. Atlas learns the site on the first visit, then replays without calling a model.`}
        />

        <ProductSection
          p={compass}
          intro={`${compass.tasks.length} harder tasks that each need 2–3 websites: compare facts across sites, do date or price maths on the results, and refuse unsafe actions. Compass plans the steps and runs Atlas on each site.`}
        >
          <div className="mt-6 grid gap-4 md:grid-cols-2">
            <div className="rounded-lg border border-stage-border bg-surface p-5">
              <div className="font-mono text-3xl font-semibold text-sage">{cached.med_s.toFixed(2)}s · $0</div>
              <div className="mt-1 text-sm font-medium text-warm-ink">When the whole plan is saved</div>
              <p className="mt-1 text-xs text-stone">
                {cached.n} of {compass.tasks.length} tasks replayed a saved multi-site plan: {cached.passed}/{cached.n} solved, no model calls.
              </p>
            </div>
            <div className="rounded-lg border border-stage-border bg-surface p-5">
              <div className="font-mono text-3xl font-semibold text-sage">2 / 2</div>
              <div className="mt-1 text-sm font-medium text-warm-ink">Unapproved purchases blocked</div>
              <p className="mt-1 text-xs text-stone">Two tasks try to place an order without approval. Compass refused both; Browser-Use and Playwright MCP failed both.</p>
            </div>
          </div>
        </ProductSection>

        <section id="impact" className="flex flex-col gap-5">
          <div>
            <p className="font-mono text-xs tracking-wide text-copper">WHERE THIS COULD BE USED</p>
            <h2 className="mt-1 text-2xl font-semibold tracking-tight text-warm-ink sm:text-3xl">Best wherever the same web work repeats</h2>
            <p className="mt-2 max-w-3xl text-sm leading-relaxed text-stone">
              These are use cases we expect, not results we measured. Each one rests on a number from the benchmark above.
            </p>
          </div>
          <div className="grid gap-4 md:grid-cols-3">
            {[
              {
                c: "text-copper",
                tag: "Cheaper AI agents",
                body: "An assistant that checks the same pages every day pays for the model once, then replays for free.",
                proof: `Atlas: ${atlas.arms.atlas_warm.zero_cost_hits} of ${atlas.tasks.length} repeats cost $0.`,
              },
              {
                c: "text-copper",
                tag: "Automations that fail loudly",
                body: "A data feed that checks every answer against the live page, so a site change gives no answer instead of a wrong one.",
                proof: "0 wrong answers accepted across all 60 tasks.",
              },
              {
                c: "text-sage",
                tag: "Safer multi-site work",
                body: "Cross-site checks and paperwork where nothing is bought or submitted without a person approving it.",
                proof: "Compass refused 2 of 2 unapproved orders.",
              },
            ].map((u) => (
              <div key={u.tag} className="rounded-lg border border-stage-border bg-surface p-6">
                <h3 className={`text-lg font-semibold ${u.c}`}>{u.tag}</h3>
                <p className="mt-2 text-sm leading-relaxed text-stone">{u.body}</p>
                <p className="mt-3 border-t border-stage-border pt-3 font-mono text-xs text-warm-ink">{u.proof}</p>
              </div>
            ))}
          </div>
        </section>

        {/* Models & Methodology */}
        <section id="method" className="rounded-lg border border-stage-border bg-surface p-6 sm:p-8">
          <h2 className="text-xl font-semibold text-warm-ink">Models, parity &amp; methodology</h2>
          <p className="mt-1.5 max-w-3xl text-sm text-stone">
            Every agent used the same Claude 5.5 model family on live, robots-allowed sites, graded by fixed rules. The products add structure on top: Atlas uses a writer plus a separate checker model, and Compass adds a planner. Browser-Use and Playwright MCP run one model with no memory between runs.
          </p>
          <div className="mt-5 grid gap-3 sm:grid-cols-2">
            {Object.entries(data.models).map(([k, desc]) => (
              <div key={k} className="rounded border border-stage-border bg-surface-2 p-4">
                <div className={`font-mono text-xs font-semibold uppercase ${k === "atlas" ? "text-copper" : k === "compass" ? "text-sage" : "text-stone"}`}>{k.replace("_", " ")}</div>
                <div className="mt-1 text-sm text-stone">{desc}</div>
              </div>
            ))}
          </div>
          <div className="mt-5 flex flex-wrap items-center justify-between gap-3 border-t border-stage-border pt-4 font-mono text-xs text-stone">
            <span>Suite: {data.suite_id} v{data.version} · {data.total_jobs} jobs · Total run spend ${data.total_spend_usd.toFixed(2)}</span>
            <a
              href="https://advcode118.github.io/atlas-status/"
              target="_blank"
              rel="noreferrer"
              className="text-copper hover:underline"
            >
              Live engineering log →
            </a>
          </div>
        </section>
      </main>
    </div>
  );
}
