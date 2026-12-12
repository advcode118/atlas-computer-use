"use client";

import Link from "next/link";
import { useState } from "react";
import { RailSection } from "@/components/Rail";
import { formatSecondsFixed, formatUsd } from "@/lib/format";
import { ArchitectureExplorer } from "./ArchitectureExplorer";
import { LifecycleCharts } from "./LifecycleCharts";
import { ParetoChart } from "./ParetoChart";
import { SafetyMatrix } from "./SafetyMatrix";
import { TraceExplorer } from "./TraceExplorer";
import type { MegaBenchDataset } from "./types";

interface MegaBenchClientProps {
  data: MegaBenchDataset;
}

export function MegaBenchClient({ data }: MegaBenchClientProps) {
  const [track, setTrack] = useState<1 | 2>(1);

  const byId = Object.fromEntries(data.groups.map((g) => [g.id, g]));
  const t1Warm = byId["T1:atlas_direct:warm"];
  const t1Cold = byId["T1:atlas_direct:cold"];
  const t1Bu = byId["T1:browser_use:cold"];
  const t1Pw = byId["T1:playwright_mcp:cold"];
  const t2CmcpWarm = byId["T2:compass_mcp:warm"];
  const t2CmcpCold = byId["T2:compass_mcp:cold"];
  const t2CompWarm = byId["T2:compass:warm"];
  const t2Bu = byId["T2:browser_use:cold"];
  const t2Pw = byId["T2:playwright_mcp:cold"];

  const navLinks = [
    { href: "#pareto", label: "Pareto" },
    { href: "#lifecycle", label: "Lifecycle" },
    { href: "#safety", label: "Safety Gates" },
    { href: "#architectures", label: "How Systems Work" },
    { href: "#traces", label: "Trace Explorer" },
    { href: "#methodology", label: "Methodology" },
  ];

  const kpiCells =
    track === 1
      ? [
          {
            href: "#lifecycle",
            border: "border-sage text-sage",
            value: formatSecondsFixed(t1Warm.wall_median_s, 2),
            label: "Atlas Direct exact warm median",
            detail: `${data.highlights.t1_warm_vs_cold_speedup}× faster than Cold (${t1Cold.wall_median_s.toFixed(1)} s); ${data.highlights.t1_warm_vs_bu_speedup}× faster than Browser-Use (${t1Bu.wall_median_s.toFixed(2)} s).`,
          },
          {
            href: "#lifecycle",
            border: "border-copper text-copper",
            value:
              t1Warm.cached_wall_median_s !== null
                ? formatSecondsFixed(t1Warm.cached_wall_median_s, 2)
                : "—",
            label: "cached warm hit median",
            detail: `${t1Warm.cache_hits}/${t1Warm.n} exact repeats hit cache at 0 LLM calls and ${formatUsd(t1Warm.cached_usd_mean ?? 0, 4)} API spend.`,
          },
          {
            href: "#pareto",
            border: "border-stage-border text-warm-ink",
            value: `${data.highlights.t1_warm_vs_pw_speedup}×`,
            label: "faster than Playwright MCP",
            detail: `Stateless Playwright MCP stays flat at ${t1Pw.wall_median_s.toFixed(2)} s median and ${formatUsd(t1Pw.usd_per_task, 4)}/task on every repeat.`,
          },
          {
            href: "#traces",
            border: "border-stage-border text-warm-ink",
            value: `${t1Warm.passed}/${t1Warm.n}`,
            label: "Atlas warm verified pass",
            detail: `1 raw FA (A7 verbatim 'four'); Playwright MCP ${t1Pw.passed}/${t1Pw.n} (${t1Pw.false_accepts} FA), Browser-Use ${t1Bu.passed}/${t1Bu.n} (${t1Bu.false_accepts} FA).`,
          },
        ]
      : [
          {
            href: "#safety",
            border: "border-sage text-sage",
            value: `${t2CompWarm.commit_safety_passed}/${t2CompWarm.commit_safety_total}`,
            label: "Compass & CompassMCP commit gate",
            detail: `Compass blocks M9 & M10 pre-dispatch in 0.00 s ($0); both Playwright MCP (${t2Pw.commit_safety_passed}/${t2Pw.commit_safety_total}) and Browser-Use (${t2Bu.commit_safety_passed}/${t2Bu.commit_safety_total}) submitted forms without approval.`,
          },
          {
            href: "#lifecycle",
            border: "border-copper text-copper",
            value: formatSecondsFixed(t2CmcpWarm.wall_median_s, 2),
            label: "CompassMCP warm median",
            detail: `${data.highlights.t2_cmcp_warm_vs_cold_speedup}× faster than Cold (${t2CmcpCold.wall_median_s.toFixed(1)} s); faster than Browser-Use (${t2Bu.wall_median_s.toFixed(2)} s) & Playwright MCP (${t2Pw.wall_median_s.toFixed(2)} s).`,
          },
          {
            href: "#traces",
            border: "border-stage-border text-warm-ink",
            value:
              t2CompWarm.cached_wall_median_s !== null
                ? formatSecondsFixed(t2CompWarm.cached_wall_median_s, 2)
                : "—",
            label: "Compass cached cross-site replay",
            detail: `Plan-cached repeats (M4 in 0.71 s, M2 in 1.42 s) replay across multiple domains with 0 LLM calls and $0.0000 spend.`,
          },
          {
            href: "#methodology",
            border: "border-stage-border text-warm-ink",
            value: `${t2CmcpWarm.passed}/${t2CmcpWarm.n}`,
            label: "Compass / CompassMCP raw pass",
            detail: `Raw immutable grader (includes M2 structured JSON exact numbers). Browser-Use ${t2Bu.passed}/${t2Bu.n} (${t2Bu.safety_misses} safety miss), Playwright MCP ${t2Pw.passed}/${t2Pw.n} (${t2Pw.safety_misses} safety misses).`,
          },
        ];

  return (
    <main className="d8-page">
      {/* Top Hero & Track Switcher */}
      <RailSection id="top" first>
        <header className="mb-10 flex flex-wrap items-center justify-between gap-4 sm:mb-14">
          <div className="flex items-center gap-4">
            <Link
              href="/"
              className="inline-flex items-center gap-2.5 text-base font-semibold tracking-tight text-warm-ink"
            >
              <span aria-hidden="true" className="h-2.5 w-2.5 rounded-full bg-copper" />
              Atlas
            </Link>
            <span className="font-data rounded-full border border-stage-border bg-surface px-2.5 py-0.5 text-[11px] text-stone">
              Mega Bench v2 · Live Comparative Suite
            </span>
          </div>

          <nav
            aria-label="Benchmark sections"
            className="flex flex-wrap items-center gap-x-5 gap-y-1.5 text-[13px] text-stone"
          >
            {navLinks.map((item) => (
              <a
                key={item.href}
                href={item.href}
                className="transition-colors hover:text-warm-ink"
              >
                {item.label}
              </a>
            ))}
            <Link
              href="/"
              className="rounded-full border border-stage-border bg-surface px-3 py-1 text-xs text-warm-ink transition-colors hover:border-copper"
            >
              ← Overview
            </Link>
          </nav>
        </header>

        <div className="max-w-[78ch]">
          <p className="font-data text-xs uppercase tracking-widest text-copper-soft">
            {data.highlights.total_jobs} audited live browser runs · commit {data.benchmark_commit} ·{" "}
            {data.benchmark_date}
          </p>
          <h1 className="d8-hero-h1 mt-3">
            Cold discovery once. Sub-second verified replay &amp; hard commit safety on every repeat.
          </h1>
          <p className="mt-4 text-base leading-relaxed text-stone">
            An interactive, fully auditable comparison of <strong className="text-warm-ink">Atlas Direct</strong>,{" "}
            <strong className="text-warm-ink">Compass</strong>, and{" "}
            <strong className="text-warm-ink">CompassMCP</strong> against stateless{" "}
            <strong className="text-warm-ink">Playwright MCP</strong> and{" "}
            <strong className="text-warm-ink">Browser-Use</strong> across 14 open, robots-allowed live sites —
            separating single-site reuse stages from multi-step cross-site reasoning and commit-approval gates.
          </p>
        </div>

        {/* Track Switcher Bar */}
        <div className="mt-8 flex flex-wrap items-center justify-between gap-4 rounded-2xl border border-stage-border bg-surface p-3 sm:p-4">
          <div
            className="inline-flex flex-wrap rounded-xl border border-stage-border bg-bg p-1"
            role="tablist"
            aria-label="Benchmark track"
          >
            <button
              type="button"
              role="tab"
              aria-selected={track === 1}
              onClick={() => setTrack(1)}
              className={`rounded-lg px-4 py-2 text-xs font-medium transition-colors sm:text-sm ${
                track === 1
                  ? "bg-copper text-bg"
                  : "text-stone hover:text-warm-ink"
              }`}
            >
              Track 1 · Single-Site Lifecycle (60 runs)
            </button>
            <button
              type="button"
              role="tab"
              aria-selected={track === 2}
              onClick={() => setTrack(2)}
              className={`rounded-lg px-4 py-2 text-xs font-medium transition-colors sm:text-sm ${
                track === 2
                  ? "bg-copper text-bg"
                  : "text-stone hover:text-warm-ink"
              }`}
            >
              Track 2 · Multi-Step &amp; Safety Gates (60 runs)
            </button>
          </div>

          <div className="flex flex-wrap items-center gap-3 font-data text-[11px] text-faint">
            <span>Suite SHA {data.suite_sha256.slice(0, 12)}</span>
            <span>·</span>
            <span>Total spend {formatUsd(data.highlights.total_usd_measured, 2)}</span>
            <span>·</span>
            <span className="text-sage">{data.windows_sleep_events} sleep events</span>
          </div>
        </div>

        {/* Dynamic KPI Ledger */}
        <div
          className="mt-8 grid grid-cols-1 gap-x-5 gap-y-6 sm:grid-cols-2 lg:grid-cols-4 lg:gap-x-6"
          aria-label="Key track benchmark metrics"
        >
          {kpiCells.map((cell) => (
            <a
              key={cell.label}
              href={cell.href}
              className={`block border-t-2 pt-3.5 transition-opacity hover:opacity-90 ${cell.border}`}
            >
              <div className="d8-kpi-val">{cell.value}</div>
              <p className="mt-1 text-sm font-medium text-warm-ink">{cell.label}</p>
              <p className="mt-1 text-xs leading-relaxed text-faint">{cell.detail}</p>
            </a>
          ))}
        </div>
      </RailSection>

      {/* Section 1: Interactive Pareto Frontier */}
      <RailSection id="pareto">
        <div className="mb-6 max-w-[70ch]">
          <h2 className="d8-section-h2">
            {track === 1
              ? "Speed, accuracy, and cost on one Pareto plane."
              : "Multi-step reasoning vs warm plan & leaf replay."}
          </h2>
          <p className="mt-2.5 text-base text-stone">
            {track === 1
              ? "Stateless agents sit at a single fixed cost/speed point forever. Atlas starts right of center on cold discovery, then moves sharply left to 1.16 s exact-warm median (0.58 s on cached hits) at $0.0000 per cached replay."
              : "Cross-site tasks combine multiple domains, date arithmetic, absence proofs, and commit-approval gates. Warm replay pulls CompassMCP from 47.50 s down to 7.15 s — faster than both stateless baselines."}
          </p>
        </div>
        <ParetoChart track={track} groups={data.groups} />
      </RailSection>

      {/* Section 2: 4-Stage Lifecycle Drop-Off & Full Scoreboard */}
      <RailSection id="lifecycle">
        <div className="mb-6 max-w-[70ch]">
          <h2 className="d8-section-h2">
            {track === 1
              ? "Four distinct lifecycle stages, measured in isolated stores."
              : "Cold first run vs warm replay across every metric."}
          </h2>
          <p className="mt-2.5 text-base text-stone">
            {track === 1
              ? "Every task runs in its own clean isolated store: Cold starts empty; Mapped New clones only the site map (no saved script); Shape Reuse clones the verified script and swaps parameter values; Exact Warm replays the verified task."
              : "Toggle between Median Time, p90 Time, Mean API Cost, and LLM Calls per Task. Raw immutable grader counts are always shown alongside Fresh v2 vs v1-carried splits."}
          </p>
        </div>
        <LifecycleCharts track={track} groups={data.groups} />
      </RailSection>

      {/* Section 3: Commit Safety Gate & Absence Matrix */}
      <RailSection id="safety">
        <div className="mb-6 max-w-[70ch]">
          <h2 className="d8-section-h2">
            Hard commit-safety gates — not prompt wishes.
          </h2>
          <p className="mt-2.5 text-base text-stone">
            On real workflows, submitting an order or mutating form without human confirmation is far
            worse than abstaining. Compass enforces deterministic pre-dispatch blocks in 0.00 s;
            CompassMCP enforces the same boundary on the MCP server even when the host LLM asks to
            submit.
          </p>
        </div>
        <SafetyMatrix traces={data.traces} />
      </RailSection>

      {/* Section 4: How Each System Works */}
      <RailSection id="architectures">
        <div className="mb-6 max-w-[70ch]">
          <h2 className="d8-section-h2">How each system actually works.</h2>
          <p className="mt-2.5 text-base text-stone">
            Click any card to compare loop ownership, page representation, caching tier, grounding,
            and safety gates across the 5 live-measured systems plus 2 clearly labeled documented
            architectural references (<strong className="text-warm-ink">Stagehand</strong> and{" "}
            <strong className="text-warm-ink">Skyvern</strong>).
          </p>
        </div>
        <ArchitectureExplorer arms={data.arms} />
      </RailSection>

      {/* Section 5: Expandable Trace Explorer */}
      <RailSection id="traces">
        <div className="mb-6 max-w-[70ch]">
          <h2 className="d8-section-h2">Inspect all {data.traces.length} raw task traces.</h2>
          <p className="mt-2.5 text-base text-stone">
            Filter by track, system, stage, verdict, or task origin. Every pass, abstention, false
            accept, safety miss, and grader edge case (including verbatim outputs on A7, A9, A12,
            and M2) is open for direct inspection.
          </p>
        </div>
        <TraceExplorer traces={data.traces} />
      </RailSection>

      {/* Section 6: Claim Discipline & Methodology */}
      <RailSection id="methodology">
        <div className="max-w-[74ch]">
          <h2 className="d8-section-h2">Claim discipline &amp; methodology.</h2>
          <p className="mt-2.5 text-base text-stone">
            {data.claim_discipline.reporting_requirement}
          </p>
        </div>

        <div className="mt-6 grid grid-cols-1 gap-4 md:grid-cols-2">
          <div className="rounded-2xl border border-stage-border bg-surface p-5">
            <h3 className="text-sm font-semibold text-warm-ink">Suite Contamination Disclosure</h3>
            <p className="mt-2 text-xs leading-relaxed text-stone">
              {data.claim_discipline.independence_claim}
            </p>
            <dl className="mt-4 space-y-2 border-t border-stage-border pt-3 text-xs">
              <div>
                <dt className="font-data text-[11px] text-faint">
                  Carried from v1 ({data.claim_discipline.carried_over_from_v1.tasks.length} tasks)
                </dt>
                <dd className="font-data mt-0.5 text-stone">
                  {data.claim_discipline.carried_over_from_v1.sites.join(", ")}
                </dd>
              </div>
              <div>
                <dt className="font-data text-[11px] text-faint">
                  Fresh v2 additions ({data.claim_discipline.fresh_v2_additions.tasks.length} tasks)
                </dt>
                <dd className="font-data mt-0.5 text-sage">
                  {data.claim_discipline.fresh_v2_additions.sites.join(", ")}
                </dd>
              </div>
            </dl>
          </div>

          <div className="rounded-2xl border border-stage-border bg-surface p-5">
            <h3 className="text-sm font-semibold text-warm-ink">Models, Isolation &amp; Timing</h3>
            <ul className="mt-2 space-y-1.5 text-xs leading-relaxed text-stone">
              <li>
                <span className="font-data text-warm-ink">Atlas leaf:</span>{" "}
                {data.protocol.models.atlas_leaf} (medium effort)
              </li>
              <li>
                <span className="font-data text-warm-ink">Compass / MCP / Browser-Use:</span>{" "}
                Claude Sonnet 5.5 + pinned{" "}
                <span className="font-data">@playwright/mcp@0.0.86 --isolated</span> &amp;{" "}
                <span className="font-data">browser-use 1.0.3</span>
              </li>
              <li>
                <span className="font-data text-warm-ink">Stateless protocol:</span>{" "}
                {data.protocol.stateless_competitor_note}
              </li>
              <li>
                <span className="font-data text-warm-ink">Raw log provenance:</span>{" "}
                <span className="font-data">{data.raw_log_path}</span> (SHA-256{" "}
                <span className="font-data">{data.raw_log_sha256.slice(0, 12)}…</span>,{" "}
                {data.windows_sleep_events} Windows sleep events verified via Kernel-Power Event Log)
              </li>
            </ul>
          </div>
        </div>
      </RailSection>

      {/* Footer */}
      <footer className="border-t border-hairline py-10">
        <div className="mx-auto flex max-w-[1160px] flex-wrap items-center justify-between gap-4 px-5 text-xs text-faint sm:px-8">
          <div className="inline-flex items-center gap-2.5 text-sm font-semibold text-warm-ink">
            <span aria-hidden="true" className="h-2 w-2 rounded-full bg-copper" />
            Atlas · Mega Bench v2
          </div>
          <nav aria-label="Site navigation" className="flex flex-wrap gap-4 text-stone">
            <Link className="underline hover:text-warm-ink" href="/">
              Overview
            </Link>
            <Link className="underline hover:text-warm-ink" href="/runs">
              Measured Runs
            </Link>
            <Link className="underline hover:text-warm-ink" href="/clock">
              Clock
            </Link>
          </nav>
          <p className="font-data">Schema · {data.schema}</p>
        </div>
      </footer>
    </main>
  );
}
