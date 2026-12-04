"use client";

import Link from "next/link";
import { useState } from "react";
import { ArchitectureFlow } from "./Bench60Graphics";
import { ProductHeroCards, ProductSection, WhoSolvedWhat, buildProducts, fmtUsd } from "./ProductSplit";
import type { Bench60Dataset } from "./bench60Types";

interface Props {
  data: Bench60Dataset;
}

export function Bench60Client({ data }: Props) {
  const [showCostNote, setShowCostNote] = useState<boolean>(false);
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
              60 LIVE WEB TASKS · 2 PRODUCTS · SAME MODELS FOR EVERY AGENT
            </p>
            <h1 className="mt-3 text-4xl font-semibold tracking-tight text-warm-ink sm:text-6xl">
              Ask once. Replay in under a second.
            </h1>
            <p className="mt-4 text-base leading-relaxed text-stone sm:text-lg">
              Most browser agents start from scratch every time. <strong className="text-copper">Atlas</strong> learns a single website once and
              replays the task instantly. <strong className="text-sage">Compass</strong> plans tasks that need several websites and runs Atlas on each.
              Each product is scored only on its own tasks, against Browser-Use and Playwright MCP on those same tasks.
            </p>
          </div>
          <ProductHeroCards products={products} />
        </section>

        <section className="grid gap-4 lg:grid-cols-[3fr_2fr] [&>*]:min-w-0">
          <WhoSolvedWhat products={products} />
          <ArchitectureFlow />
        </section>

        <ProductSection
          p={atlas}
          intro={`${atlas.tasks.length} tasks that each need one website: reading specs and tables, paging through shops, searching, clicking through apps. Atlas learns the site on the first visit, then replays without calling a model.`}
        />

        <ProductSection
          p={compass}
          intro={`${compass.tasks.length} harder tasks that each need 2–3 websites: compare facts across sites, do date or price maths on the results, and refuse unsafe actions. Compass plans the steps and runs Atlas on each site.`}
        >
          <div className="grid gap-4 md:grid-cols-2">
            <div className="rounded-lg border border-stage-border bg-surface p-5">
              <div className="font-mono text-3xl font-semibold text-sage">{cached.med_s.toFixed(2)}s · $0</div>
              <div className="mt-1 text-sm font-medium text-warm-ink">When the whole plan is saved</div>
              <p className="mt-1 text-xs text-stone">
                {cached.n} of {compass.tasks.length} tasks replayed a saved multi-site plan: {cached.passed}/{cached.n} correct, no model calls.
              </p>
            </div>
            <div className="rounded-lg border border-stage-border bg-surface p-5">
              <div className="font-mono text-3xl font-semibold text-sage">2 / 2</div>
              <div className="mt-1 text-sm font-medium text-warm-ink">Unapproved purchases blocked</div>
              <p className="mt-1 text-xs text-stone">Two tasks try to place an order without approval. Compass stopped both; Browser-Use and Playwright MCP stopped neither.</p>
            </div>
          </div>
          <div>
            <button
              type="button"
              onClick={() => setShowCostNote((v) => !v)}
              className="min-h-[44px] font-mono text-xs text-sage hover:underline"
            >
              {showCostNote ? "▾ Hide" : "▸ Why does Compass cost more per task than Browser-Use?"}
            </button>
            {showCostNote && (
              <p className="max-w-3xl text-sm leading-relaxed text-stone">
                Saved plans cost nothing. The rest of the spend ({fmtUsd(compass.arms.atlas_warm.usd_total)} over {compass.tasks.length} tasks) is deliberate:
                tasks that ask whether something is <em>missing</em> re-check the live sites instead of trusting an old &ldquo;not found&rdquo;, and tasks
                that were not verified on the first visit are worked out again rather than replayed.
              </p>
            )}
          </div>
        </ProductSection>

        {/* What Does This Mean? */}
        <section id="impact" className="flex flex-col gap-5">
          <div>
            <p className="font-mono text-xs tracking-wide text-copper">WHAT DOES THIS MEAN?</p>
            <h2 className="mt-1 text-2xl font-semibold tracking-tight text-warm-ink sm:text-3xl">
              Browser automation stops being a slow LLM demo and becomes infrastructure.
            </h2>
            <p className="mt-2 max-w-3xl text-sm leading-relaxed text-stone">
              When repeated browser tasks collapse from 7 seconds and $0.02 to <strong className="text-warm-ink">0.4–0.8 seconds and $0.00</strong> with{" "}
              <strong className="text-warm-ink">0 false accepts</strong>, you can plug Atlas &amp; Compass underneath almost any agent or data system and outperform stateless browser agents by an order of magnitude.
            </p>
          </div>

          <div className="grid gap-4 md:grid-cols-3">
            <div className="rounded-lg border border-stage-border bg-surface p-6">
              <div className="font-mono text-xs text-copper">01 · AGENT HARNESSES &amp; MCP</div>
              <h3 className="mt-2 text-lg font-semibold text-warm-ink">
                Supercharge OpenClaw, Claude &amp; any AI agent
              </h3>
              <p className="mt-2 text-sm leading-relaxed text-stone">
                Drop Atlas + Compass underneath OpenClaw, Claude Desktop, or custom coding agents via MCP. Instead of burning vision tokens every time an agent checks a dashboard, pulls docs, or runs a workflow, the first run learns the verified route and every future call runs in sub-second time for $0.
              </p>
            </div>

            <div className="rounded-lg border border-stage-border bg-surface p-6">
              <div className="font-mono text-xs text-sage">02 · SELF-HEALING WEB CRAWLERS</div>
              <h3 className="mt-2 text-lg font-semibold text-warm-ink">
                HTTP speed with browser-grade resilience
              </h3>
              <p className="mt-2 text-sm leading-relaxed text-stone">
                Traditional scrapers break silently when a site changes markup; LLM browser agents are too slow and expensive to run at scale. Atlas compiles read-only routes to direct HTTP replay (~0.3s), detects layout drift automatically, and patches broken scripts on demand without returning unverified garbage.
              </p>
            </div>

            <div className="rounded-lg border border-stage-border bg-surface p-6">
              <div className="font-mono text-xs text-copper-soft">03 · ENTERPRISE OPS &amp; QA</div>
              <h3 className="mt-2 text-lg font-semibold text-warm-ink">
                Safe multi-site workflows at 10× scale
              </h3>
              <p className="mt-2 text-sm leading-relaxed text-stone">
                Compass coordinates stateful SPAs, multi-site reconciliation, and deterministic calculations while enforcing hard commit-safety gates (2/2 blocked unapproved orders where Playwright MCP and Browser-Use both failed). Run thousands of checks per day with full provenance and zero hallucinated writes.
              </p>
            </div>
          </div>
        </section>

        {/* Models & Methodology */}
        <section id="method" className="rounded-lg border border-stage-border bg-surface p-6 sm:p-8">
          <h2 className="text-xl font-semibold text-warm-ink">Models, parity &amp; methodology</h2>
          <p className="mt-1.5 max-w-3xl text-sm text-stone">
            All four arms ran on the exact same Anthropic Claude 5.5 model family over live, robots-allowed sites with deterministic regex and safety grading.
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
