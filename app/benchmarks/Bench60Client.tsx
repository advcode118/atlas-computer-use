"use client";

import Link from "next/link";
import { useState } from "react";
import {
  ArchitectureFlow,
  CategoryDumbbell,
  LatencyBeeswarm,
  ParetoFrontier,
} from "./Bench60Graphics";
import type { ArmSummary, Bench60Dataset } from "./bench60Types";

interface Props {
  data: Bench60Dataset;
}

type ScopeKey = "all" | "atlas_t1" | "compass_t2";
type MetricKey = "time" | "accuracy" | "price";

const ARM_META: { id: string; label: string; short: string; kind: "warm" | "cold" | "baseline" }[] = [
  { id: "atlas_warm", label: "Atlas + Compass (warm)", short: "Warm reuse", kind: "warm" },
  { id: "browser_use", label: "Browser-Use (cold)", short: "Browser-Use", kind: "baseline" },
  { id: "playwright_mcp", label: "Playwright MCP (cold)", short: "Playwright MCP", kind: "baseline" },
  { id: "atlas_cold", label: "Atlas + Compass (cold)", short: "First visit", kind: "cold" },
];

const COMPLEXITY_STYLE: Record<string, string> = {
  Standard: "border-stage-border text-stone",
  Moderate: "border-copper/40 text-copper-soft",
  Complex: "border-sage/40 text-sage",
  Frontier: "border-copper text-copper",
};

function fmtUsd(v: number): string {
  if (v === 0) return "$0.00";
  if (v < 0.001) return `$${v.toFixed(5)}`;
  if (v < 0.1) return `$${v.toFixed(4)}`;
  return `$${v.toFixed(2)}`;
}

function armLabelForScope(armId: string, scope: ScopeKey): string {
  if (armId === "atlas_warm") {
    return scope === "atlas_t1" ? "Atlas Direct (warm)" : scope === "compass_t2" ? "Compass (warm)" : "Atlas + Compass (warm)";
  }
  if (armId === "atlas_cold") {
    return scope === "atlas_t1" ? "Atlas Direct (cold)" : scope === "compass_t2" ? "Compass (cold)" : "Atlas + Compass (cold)";
  }
  return armId === "browser_use" ? "Browser-Use (cold)" : "Playwright MCP (cold)";
}

export function Bench60Client({ data }: Props) {
  const [scope, setScope] = useState<ScopeKey>("all");
  const [metric, setMetric] = useState<MetricKey>("time");
  const [selectedCatId, setSelectedCatId] = useState<string>("frontier_hard");
  const [showCostNote, setShowCostNote] = useState<boolean>(false);
  const [showTasks, setShowTasks] = useState<boolean>(true);

  const scopeArms = data.scopes[scope];
  const allWarm = data.scopes.all.atlas_warm;
  const allBu = data.scopes.all.browser_use;
  const allPw = data.scopes.all.playwright_mcp;
  const t1Warm = data.scopes.atlas_t1.atlas_warm;
  const t2Warm = data.scopes.compass_t2.atlas_warm;
  const cachedCompass = data.compass_cached_plan_warm;

  const speedupVsBu = allWarm.med_s > 0 ? (allBu.med_s / allWarm.med_s).toFixed(1) : "—";
  const speedupVsPw = allWarm.med_s > 0 ? (allPw.med_s / allWarm.med_s).toFixed(1) : "—";

  const selectedCat = data.categories.find((c) => c.id === selectedCatId) ?? data.categories[0];

  const chartRows = ARM_META.map((m) => {
    const stats: ArmSummary = scopeArms[m.id];
    const value =
      metric === "time"
        ? stats.med_s
        : metric === "accuracy"
          ? stats.pass_pct
          : stats.usd_per_task;
    return { ...m, label: armLabelForScope(m.id, scope), stats, value };
  });

  const maxVal =
    metric === "accuracy"
      ? 100
      : Math.max(...chartRows.map((r) => r.value), 0.0001);

  return (
    <div className="d8-page">
      {/* Top sticky navigation */}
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
          <nav className="flex items-center gap-5 text-xs text-stone">
            <a href="#products" className="hover:text-warm-ink">Atlas vs Compass</a>
            <a href="#compare" className="hover:text-warm-ink">Compare</a>
            <a href="#categories" className="hover:text-warm-ink">By Complexity</a>
            <a href="#impact" className="hover:text-warm-ink">What This Means</a>
            <a href="#method" className="hidden hover:text-warm-ink sm:inline">Models</a>
          </nav>
        </div>
      </header>

      <main className="mx-auto flex max-w-6xl flex-col gap-16 px-5 py-12 sm:px-8 sm:py-16">
        {/* Hero */}
        <section className="flex flex-col gap-8">
          <div className="max-w-3xl">
            <p className="font-mono text-xs tracking-wide text-copper">
              60 LIVE WEB TASKS · 9 COMPLEXITY CATEGORIES · CLAUDE 5.5 MODEL PARITY
            </p>
            <h1 className="mt-3 text-4xl font-semibold tracking-tight text-warm-ink sm:text-6xl">
              Ask once. Replay in 0.8s.
            </h1>
            <p className="mt-4 text-base leading-relaxed text-stone sm:text-lg">
              Most browser agents start from scratch on every visit—burning 6–15 seconds and fresh tokens every time.{" "}
              <strong className="text-warm-ink">Atlas</strong> compiles single-site tasks into verified scripts and direct HTTP replay;{" "}
              <strong className="text-warm-ink">Compass</strong> orchestrates multi-site workflows with grounded math and hard safety gates.
            </p>
          </div>

          {/* 4 Headline KPIs */}
          <div className="grid grid-cols-2 gap-3 sm:grid-cols-4 sm:gap-4">
            <div className="rounded-lg border border-copper/50 bg-surface p-5">
              <div className="font-mono text-3xl font-semibold text-copper sm:text-4xl">
                {allWarm.med_s.toFixed(2)}s
              </div>
              <div className="mt-1.5 text-sm font-medium text-warm-ink">All-60 warm median</div>
              <div className="mt-1 font-mono text-[11px] text-stone">
                {speedupVsBu}× vs Browser-Use · {speedupVsPw}× vs Playwright
              </div>
            </div>

            <div className="rounded-lg border border-sage/40 bg-surface p-5">
              <div className="font-mono text-3xl font-semibold text-sage sm:text-4xl">
                {allWarm.pass_pct.toFixed(1)}%
              </div>
              <div className="mt-1.5 text-sm font-medium text-warm-ink">Verified accuracy</div>
              <div className="mt-1 font-mono text-[11px] text-stone">
                {allWarm.passed}/{allWarm.n} pass · 0 False Accepts
              </div>
            </div>

            <div className="rounded-lg border border-stage-border bg-surface p-5">
              <div className="font-mono text-3xl font-semibold text-warm-ink sm:text-4xl">
                {fmtUsd(t1Warm.usd_per_task)}
              </div>
              <div className="mt-1.5 text-sm font-medium text-warm-ink">Atlas warm cost / task</div>
              <div className="mt-1 font-mono text-[11px] text-stone">
                {t1Warm.zero_cost_hits}/{t1Warm.n} tasks ran at $0.00
              </div>
            </div>

            <div className="rounded-lg border border-stage-border bg-surface p-5">
              <div className="font-mono text-3xl font-semibold text-sage sm:text-4xl">
                2 / 2
              </div>
              <div className="mt-1.5 text-sm font-medium text-warm-ink">Commit safety gates</div>
              <div className="mt-1 font-mono text-[11px] text-stone">
                Browser-Use 0/2 · Playwright 0/2
              </div>
            </div>
          </div>

          {/* Visual Hero Chart: All 60 tasks plotted by wall time */}
          <LatencyBeeswarm data={data} />
        </section>

        {/* Two Visual Explorers Side by Side: Pareto Frontier + Architecture Flow */}
        <section className="grid gap-4 lg:grid-cols-2">
          <ParetoFrontier data={data} />
          <ArchitectureFlow />
        </section>

        {/* Two Distinct Products: Atlas vs Compass */}
        <section id="products" className="flex flex-col gap-5">
          <div>
            <h2 className="text-2xl font-semibold tracking-tight text-warm-ink sm:text-3xl">
              Two products, one stack
            </h2>
            <p className="mt-1.5 max-w-2xl text-sm text-stone">
              Atlas and Compass solve different layers of browser automation. Click either card to filter the benchmark comparison below.
            </p>
          </div>

          <div className="grid gap-4 md:grid-cols-2">
            <button
              type="button"
              onClick={() => { setScope("atlas_t1"); document.getElementById("compare")?.scrollIntoView({ behavior: "smooth" }); }}
              className={`group rounded-lg border p-6 text-left transition ${
                scope === "atlas_t1"
                  ? "border-copper bg-surface-2"
                  : "border-stage-border bg-surface hover:border-copper/60"
              }`}
            >
              <div className="flex items-center justify-between">
                <span className="rounded bg-copper/15 px-2.5 py-0.5 font-mono text-xs text-copper">
                  ATLAS · SINGLE-SITE RUNTIME
                </span>
                <span className="font-mono text-xs text-stone">40 Track 1 tasks →</span>
              </div>
              <h3 className="mt-3 text-xl font-semibold text-warm-ink">
                Site compiler &amp; sub-second replay
              </h3>
              <p className="mt-2 text-sm leading-relaxed text-stone">
                Maps a site on first contact, writes one AST-guarded Playwright script, verifies every answer verbatim against the live page, and compiles read-only routes to direct HTTP replay.
              </p>
              <div className="mt-5 grid grid-cols-3 gap-3 border-t border-stage-border pt-4 font-mono">
                <div>
                  <div className="text-lg font-semibold text-copper">{t1Warm.med_s.toFixed(2)}s</div>
                  <div className="text-[11px] text-stone">warm median</div>
                </div>
                <div>
                  <div className="text-lg font-semibold text-sage">{t1Warm.passed}/{t1Warm.n}</div>
                  <div className="text-[11px] text-stone">{t1Warm.pass_pct}% · 0 FA</div>
                </div>
                <div>
                  <div className="text-lg font-semibold text-warm-ink">{fmtUsd(t1Warm.usd_total)}</div>
                  <div className="text-[11px] text-stone">all 40 warm</div>
                </div>
              </div>
            </button>

            <button
              type="button"
              onClick={() => { setScope("compass_t2"); document.getElementById("compare")?.scrollIntoView({ behavior: "smooth" }); }}
              className={`group rounded-lg border p-6 text-left transition ${
                scope === "compass_t2"
                  ? "border-sage bg-surface-2"
                  : "border-stage-border bg-surface hover:border-sage/60"
              }`}
            >
              <div className="flex items-center justify-between">
                <span className="rounded bg-sage/15 px-2.5 py-0.5 font-mono text-xs text-sage">
                  COMPASS · MULTI-SITE ORCHESTRATOR
                </span>
                <span className="font-mono text-xs text-stone">20 Track 2 tasks →</span>
              </div>
              <h3 className="mt-3 text-xl font-semibold text-warm-ink">
                Cross-site planning, grounded math &amp; safety
              </h3>
              <p className="mt-2 text-sm leading-relaxed text-stone">
                Decomposes complex goals across 2–4 sites, runs parallel Atlas leaves, computes verified dates/sums deterministically, caches full multi-site plans, and blocks unapproved commits.
              </p>
              <div className="mt-5 grid grid-cols-3 gap-3 border-t border-stage-border pt-4 font-mono">
                <div>
                  <div className="text-lg font-semibold text-copper">{cachedCompass.med_s.toFixed(2)}s</div>
                  <div className="text-[11px] text-stone">cached plan med</div>
                </div>
                <div>
                  <div className="text-lg font-semibold text-sage">{t2Warm.passed}/{t2Warm.n}</div>
                  <div className="text-[11px] text-stone">{t2Warm.pass_pct}% · 0 FA</div>
                </div>
                <div>
                  <div className="text-lg font-semibold text-warm-ink">$0.00</div>
                  <div className="text-[11px] text-stone">{cachedCompass.n} cached plans</div>
                </div>
              </div>
            </button>
          </div>
        </section>

        {/* Interactive Speed / Accuracy / Price Comparison */}
        <section id="compare" className="rounded-lg border border-stage-border bg-surface p-6 sm:p-8">
          <div className="flex flex-col justify-between gap-4 sm:flex-row sm:items-end">
            <div>
              <h2 className="text-2xl font-semibold tracking-tight text-warm-ink">
                Speed, accuracy &amp; price head-to-head
              </h2>
              <p className="mt-1 text-sm text-stone">
                Switch between Time, Accuracy, and Price — or slice by product. Lower is better for Time and Price; higher is better for Accuracy.
              </p>
            </div>

            <div className="flex shrink-0 flex-nowrap gap-2">
              {(
                [
                  ["all", "All 60"],
                  ["atlas_t1", "Atlas (40)"],
                  ["compass_t2", "Compass (20)"],
                ] as [ScopeKey, string][]
              ).map(([k, lbl]) => (
                <button
                  key={k}
                  type="button"
                  onClick={() => setScope(k)}
                  className={`whitespace-nowrap rounded px-3 py-1.5 font-mono text-xs transition ${
                    scope === k
                      ? "bg-copper text-[#100d0b] font-semibold"
                      : "border border-stage-border bg-surface-2 text-stone hover:text-warm-ink"
                  }`}
                >
                  {lbl}
                </button>
              ))}
            </div>
          </div>

          {/* Metric tabs */}
          <div className="mt-5 flex flex-wrap gap-2 border-b border-stage-border pb-4">
            {(
              [
                ["time", "Median Time (s)"],
                ["accuracy", "Accuracy (%) & FA"],
                ["price", "Cost / Task ($)"],
              ] as [MetricKey, string][]
            ).map(([k, lbl]) => (
              <button
                key={k}
                type="button"
                onClick={() => setMetric(k)}
                className={`rounded px-3 py-1.5 text-xs font-medium transition ${
                  metric === k
                    ? "border border-copper bg-copper/15 text-copper"
                    : "border border-stage-border text-stone hover:text-warm-ink"
                }`}
              >
                {lbl}
              </button>
            ))}
          </div>

          {/* Interactive SVG horizontal bars */}
          <div className="mt-6 flex flex-col gap-4">
            {chartRows.map((row) => {
              const pct = Math.max(2, Math.min(100, (row.value / maxVal) * 100));
              const barColor =
                metric === "accuracy"
                  ? row.kind === "warm"
                    ? "bg-sage"
                    : "bg-[#6ee7b7]/55"
                  : row.kind === "warm"
                    ? "bg-copper"
                    : row.kind === "cold"
                      ? "bg-[#7c9ea6]"
                      : "bg-[#5a5047]";
              const display =
                metric === "time"
                  ? `${row.stats.med_s.toFixed(2)}s  (p90 ${row.stats.p90_s.toFixed(1)}s)`
                  : metric === "accuracy"
                    ? `${row.stats.pass_pct.toFixed(1)}% (${row.stats.passed}/${row.stats.n}) · ${row.stats.fa} FA`
                    : `${fmtUsd(row.stats.usd_per_task)}/task  (total ${fmtUsd(row.stats.usd_total)})`;

              return (
                <div key={row.id} className="grid grid-cols-1 items-center gap-2 sm:grid-cols-[210px_1fr_200px]">
                  <div className={`text-sm ${row.kind === "warm" ? "font-semibold text-warm-ink" : "text-stone"}`}>
                    {row.label}
                  </div>
                  <div className="h-6 w-full overflow-hidden rounded bg-[#100d0b]">
                    <div
                      className={`h-full rounded transition-all duration-300 ${barColor}`}
                      style={{ width: `${pct}%` }}
                    />
                  </div>
                  <div className={`font-mono text-xs sm:text-right ${row.kind === "warm" ? "font-semibold text-copper" : "text-stone"}`}>
                    {display}
                  </div>
                </div>
              );
            })}
          </div>

          {/* Click-to-explain cost transparency note */}
          <div className="mt-6 border-t border-stage-border pt-4">
            <button
              type="button"
              onClick={() => setShowCostNote((v) => !v)}
              className="font-mono text-xs text-copper hover:underline"
            >
              {showCostNote ? "▾ Hide explanation" : "▸ Why isn’t Compass warm $0.00 on every single Track 2 task?"}
            </button>
            {showCostNote && (
              <p className="mt-2.5 max-w-3xl text-sm leading-relaxed text-stone">
                On all <strong className="text-warm-ink">{cachedCompass.n}</strong> multi-site tasks that hit a saved Compass plan, warm replay took{" "}
                <strong className="text-copper">{cachedCompass.med_s.toFixed(2)}s median</strong> at{" "}
                <strong className="text-copper">$0.0000</strong> (zero LLM calls). The remaining Track 2 warm spend comes from two intentional safety behaviors:
                (1) absence-check tasks (<code className="font-mono text-xs">B48–B50</code>) intentionally re-verify live pages rather than caching &ldquo;not found&rdquo; forever, and
                (2) tasks that abstained on cold ran fresh on warm rather than caching an unverified trace.
              </p>
            )}
          </div>
        </section>

        {/* Interactive 9-Category Complexity Explorer */}
        <section id="categories" className="flex flex-col gap-5">
          <div>
            <h2 className="text-2xl font-semibold tracking-tight text-warm-ink sm:text-3xl">
              Explore by task complexity
            </h2>
            <p className="mt-1.5 max-w-2xl text-sm text-stone">
              Click any of the 9 categories to open its speed &amp; cost chart, plain-English explanation, and task-by-task results.
            </p>
          </div>

          {/* Visual Speedup Dumbbell across all 9 tiers */}
          <CategoryDumbbell
            categories={data.categories}
            selectedId={selectedCat.id}
            onSelect={(id) => setSelectedCatId(id)}
          />

          {/* 9 Clickable Category Cards */}
          <div className="grid grid-cols-1 gap-3 sm:grid-cols-2 lg:grid-cols-3">
            {data.categories.map((cat) => {
              const active = cat.id === selectedCat.id;
              const warm = cat.arms.atlas_warm;
              const bu = cat.arms.browser_use;
              const ratio = warm.med_s > 0 ? `${(bu.med_s / warm.med_s).toFixed(1)}×` : "∞";
              return (
                <button
                  key={cat.id}
                  type="button"
                  onClick={() => setSelectedCatId(cat.id)}
                  className={`rounded-lg border p-4 text-left transition ${
                    active
                      ? "border-copper bg-surface-2 ring-1 ring-copper/60"
                      : "border-stage-border bg-surface hover:border-copper/50"
                  }`}
                >
                  <div className="flex items-center justify-between gap-2">
                    <span className={`rounded border px-2 py-0.5 font-mono text-[10px] ${COMPLEXITY_STYLE[cat.complexity] || ""}`}>
                      {cat.complexity}
                    </span>
                    <span className="font-mono text-[11px] text-stone">
                      {cat.product} · {cat.task_count} tasks
                    </span>
                  </div>
                  <div className="mt-2.5 text-base font-semibold text-warm-ink">{cat.label}</div>
                  <div className="mt-3 flex items-baseline justify-between font-mono text-xs">
                    <span className="text-copper">{warm.med_s.toFixed(2)}s warm</span>
                    <span className="text-stone">vs {bu.med_s.toFixed(2)}s BU ({ratio})</span>
                  </div>
                  <div className="mt-1 flex items-center justify-between font-mono text-[11px] text-stone">
                    <span className="text-sage">{warm.passed}/{warm.n} pass · {warm.fa} FA</span>
                    <span>{active ? "Selected ▾" : "Inspect →"}</span>
                  </div>
                </button>
              );
            })}
          </div>

          {/* Pop-open Detail Drawer for Selected Category */}
          <div className="rounded-lg border border-copper/50 bg-surface p-6">
            <div className="flex flex-col justify-between gap-3 sm:flex-row sm:items-start">
              <div className="max-w-2xl">
                <div className="flex items-center gap-2 font-mono text-xs">
                  <span className="text-copper">{selectedCat.complexity.toUpperCase()}</span>
                  <span className="text-stone">·</span>
                  <span className="text-stone">{selectedCat.product}</span>
                  <span className="text-stone">·</span>
                  <span className="text-stone">{selectedCat.task_count} tasks</span>
                </div>
                <h3 className="mt-1 text-xl font-semibold text-warm-ink">{selectedCat.label}</h3>
                <p className="mt-1.5 text-sm text-stone">{selectedCat.description}</p>
              </div>
              <button
                type="button"
                onClick={() => setShowTasks((v) => !v)}
                className="shrink-0 rounded border border-stage-border bg-surface-2 px-3 py-1.5 font-mono text-xs text-warm-ink hover:border-copper"
              >
                {showTasks ? "Hide task rows" : `Show ${selectedCat.task_count} task rows`}
              </button>
            </div>

            {/* Category visual latency bars */}
            <div className="mt-5 flex flex-col gap-2.5 rounded border border-stage-border bg-[#100d0b] p-4">
              <div className="font-mono text-[11px] text-stone">MEDIAN LATENCY IN THIS CATEGORY (LOWER IS BETTER)</div>
              {(() => {
                const catMax = Math.max(...ARM_META.map((m) => selectedCat.arms[m.id]?.med_s || 0), 0.5);
                return ARM_META.map((m) => {
                  const a = selectedCat.arms[m.id];
                  const w = Math.max(2, Math.min(100, (a.med_s / catMax) * 100));
                  const col = m.kind === "warm" ? "bg-copper" : m.kind === "cold" ? "bg-[#7c9ea6]" : "bg-[#5a5047]";
                  return (
                    <div key={m.id} className="grid grid-cols-[175px_1fr_95px] items-center gap-3 text-xs">
                      <span className={m.kind === "warm" ? "font-semibold text-warm-ink" : "text-stone"}>{m.short}</span>
                      <div className="h-3.5 overflow-hidden rounded bg-surface">
                        <div className={`h-full rounded transition-all duration-300 ${col}`} style={{ width: `${w}%` }} />
                      </div>
                      <span className={`text-right font-mono ${m.kind === "warm" ? "font-semibold text-copper" : "text-stone"}`}>
                        {a.med_s.toFixed(2)}s
                      </span>
                    </div>
                  );
                });
              })()}
            </div>

            {/* Category 4-arm comparison mini-table */}
            <div className="mt-5 overflow-x-auto">
              <table className="w-full border-collapse text-left text-xs">
                <thead>
                  <tr className="border-b border-stage-border font-mono text-[11px] text-stone">
                    <th className="py-2 pr-4">Arm</th>
                    <th className="py-2 px-3 text-right">Accuracy</th>
                    <th className="py-2 px-3 text-right">FA</th>
                    <th className="py-2 px-3 text-right">Median Time</th>
                    <th className="py-2 px-3 text-right">P90 Time</th>
                    <th className="py-2 pl-3 text-right">Total Cost</th>
                  </tr>
                </thead>
                <tbody className="font-mono">
                  {ARM_META.map((m) => {
                    const a = selectedCat.arms[m.id];
                    return (
                      <tr
                        key={m.id}
                        className={`border-b border-stage-border/60 ${m.kind === "warm" ? "bg-copper/8" : ""}`}
                      >
                        <td className="py-2.5 pr-4 font-sans text-sm text-warm-ink">{m.label}</td>
                        <td className={`py-2.5 px-3 text-right ${a.pass_pct >= 90 ? "text-sage" : "text-warm-ink"}`}>
                          {a.pass_pct.toFixed(0)}% ({a.passed}/{a.n})
                        </td>
                        <td className={`py-2.5 px-3 text-right ${a.fa > 0 ? "text-wrong" : "text-sage"}`}>
                          {a.fa}
                        </td>
                        <td className={`py-2.5 px-3 text-right ${m.kind === "warm" ? "font-semibold text-copper" : "text-stone"}`}>
                          {a.med_s.toFixed(2)}s
                        </td>
                        <td className="py-2.5 px-3 text-right text-stone">{a.p90_s.toFixed(2)}s</td>
                        <td className={`py-2.5 pl-3 text-right ${m.kind === "warm" ? "text-copper" : "text-stone"}`}>
                          {fmtUsd(a.usd_total)}
                        </td>
                      </tr>
                    );
                  })}
                </tbody>
              </table>
            </div>

            {/* Expandable task-by-task drilldown */}
            {showTasks && (
              <div className="mt-5 overflow-x-auto border-t border-stage-border pt-4">
                <table className="w-full border-collapse text-left text-xs">
                  <thead>
                    <tr className="border-b border-stage-border font-mono text-[11px] text-stone">
                      <th className="py-2 pr-3">Task</th>
                      <th className="py-2 px-2 text-right">Warm</th>
                      <th className="py-2 px-2 text-right">Cold</th>
                      <th className="py-2 px-2 text-right">Browser-Use</th>
                      <th className="py-2 pl-2 text-right">Playwright MCP</th>
                    </tr>
                  </thead>
                  <tbody>
                    {selectedCat.tasks.map((t) => {
                      const cell = (aid: string) => {
                        const r = t.results[aid];
                        if (!r) return <span className="text-stone">—</span>;
                        const status = r.passed ? (
                          <span className="text-sage">PASS</span>
                        ) : r.fa ? (
                          <span className="text-wrong">FA</span>
                        ) : (
                          <span className="text-stone">FAIL</span>
                        );
                        return (
                          <span className="font-mono">
                            {status} · {r.wall_s.toFixed(2)}s · {r.usd === 0 ? "$0" : `$${r.usd.toFixed(3)}`}
                          </span>
                        );
                      };
                      return (
                        <tr key={t.id} className="border-b border-stage-border/50 align-top">
                          <td className="py-2.5 pr-3">
                            <div className="font-mono text-xs font-semibold text-warm-ink">{t.id}</div>
                            <div className="mt-0.5 max-w-md text-xs text-stone">{t.prompt.slice(0, 140)}{t.prompt.length > 140 ? "…" : ""}</div>
                          </td>
                          <td className="whitespace-nowrap py-2.5 px-2 text-right">{cell("atlas_warm")}</td>
                          <td className="whitespace-nowrap py-2.5 px-2 text-right">{cell("atlas_cold")}</td>
                          <td className="whitespace-nowrap py-2.5 px-2 text-right">{cell("browser_use")}</td>
                          <td className="whitespace-nowrap py-2.5 pl-2 text-right">{cell("playwright_mcp")}</td>
                        </tr>
                      );
                    })}
                  </tbody>
                </table>
              </div>
            )}
          </div>
        </section>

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
                <div className="font-mono text-xs font-semibold uppercase text-copper">{k.replace("_", " ")}</div>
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
