"use client";

import { useMemo, useState } from "react";
import { ChartFrame } from "@/components/ChartFrame";
import { formatSecondsFixed, formatUsd } from "@/lib/format";
import { groupAccentColor, type GroupSummary } from "./types";

interface LifecycleChartsProps {
  track: 1 | 2;
  groups: GroupSummary[];
}

type MetricKey = "wall_median_s" | "wall_p90_s" | "usd_per_task" | "calls_per_task";

const METRIC_OPTIONS: { key: MetricKey; label: string; unit: string }[] = [
  { key: "wall_median_s", label: "Median Time", unit: "s" },
  { key: "wall_p90_s", label: "p90 Time", unit: "s" },
  { key: "usd_per_task", label: "Mean Cost", unit: "USD" },
  { key: "calls_per_task", label: "LLM Calls", unit: "calls" },
];

export function LifecycleCharts({ track, groups }: LifecycleChartsProps) {
  const [metric, setMetric] = useState<MetricKey>("wall_median_s");

  const trackGroups = useMemo(
    () => groups.filter((g) => g.track === track),
    [groups, track],
  );

  const atlasGroups = useMemo(
    () => trackGroups.filter((g) => g.family === "atlas"),
    [trackGroups],
  );

  const competitorGroups = useMemo(
    () => trackGroups.filter((g) => g.family === "competitor"),
    [trackGroups],
  );

  const maxVal = useMemo(() => {
    const vals = trackGroups.map((g) => Number(g[metric] || 0));
    return Math.max(...vals, 0.001) * 1.12;
  }, [trackGroups, metric]);

  const formatMetric = (g: GroupSummary, key: MetricKey): string => {
    if (key === "wall_median_s") return formatSecondsFixed(g.wall_median_s, 2);
    if (key === "wall_p90_s") return formatSecondsFixed(g.wall_p90_s, 1);
    if (key === "usd_per_task") return formatUsd(g.usd_per_task, 4);
    return `${g.calls_per_task.toFixed(2)} calls`;
  };

  const metricToggle = (
    <div
      className="inline-flex flex-wrap rounded-full border border-stage-border bg-bg p-0.5 text-[11px]"
      role="group"
      aria-label="Comparison metric"
    >
      {METRIC_OPTIONS.map((opt) => (
        <button
          key={opt.key}
          type="button"
          aria-pressed={metric === opt.key}
          onClick={() => setMetric(opt.key)}
          className={`rounded-full px-2.5 py-1 font-medium transition-colors ${
            metric === opt.key ? "bg-surface-2 text-warm-ink" : "text-faint hover:text-stone"
          }`}
        >
          {opt.label}
        </button>
      ))}
    </div>
  );

  return (
    <div className="space-y-6">
      <ChartFrame
        variant="solid"
        title={
          track === 1
            ? "Track 1 · 4-Stage Atlas Lifecycle vs Stateless Competitors"
            : "Track 2 · Cold → Warm Speedup vs Stateless Competitors"
        }
        badge={track === 1 ? "Cold → Mapped → Shape → Warm" : "Plan & Leaf Cache"}
        badgeTone="sage"
        headerRight={metricToggle}
        caption={
          track === 1
            ? "Stateless agents (Playwright MCP, Browser-Use) pay the same cold latency and LLM cost on every repeat. Atlas pays discovery once, then drops 23.15× from Cold (26.83 s) to Exact Warm (1.16 s median; 0.58 s / $0.0000 across the 6 cached hits)."
            : "On multi-step cross-site tasks, CompassMCP drops 6.65× from Cold (47.50 s) to Warm (7.15 s median), beating both stateless competitors on wall time while enforcing 2/2 commit-safety blocks. Compass cached plan hits (M4, M2) replay in 0.71 s–1.42 s at 0 LLM calls and $0.0000."
        }
      >
        <div className="space-y-6">
          {/* Atlas / Compass progression bars */}
          <div>
            <div className="mb-3 flex items-center justify-between text-xs text-faint">
              <span className="font-data uppercase tracking-wider">
                {track === 1 ? "Atlas Direct · 4 Lifecycle Stages" : "Atlas / Compass Stack (Cold → Warm)"}
              </span>
              <span className="font-data">Lower is better</span>
            </div>

            <div className="space-y-3">
              {atlasGroups.map((g) => {
                const val = Number(g[metric] || 0);
                const pct = Math.max(2, Math.min(100, (val / maxVal) * 100));
                const color = groupAccentColor(g);
                const isHighlight =
                  (track === 1 && g.mode === "warm") ||
                  (track === 2 && g.arm === "compass_mcp" && g.mode === "warm");

                return (
                  <div
                    key={g.id}
                    className={`rounded-xl border px-3.5 py-3 ${
                      isHighlight
                        ? "border-sage/35 bg-surface-2"
                        : "border-stage-border bg-surface/80"
                    }`}
                  >
                    <div className="flex flex-wrap items-baseline justify-between gap-2">
                      <div className="flex flex-wrap items-center gap-2">
                        <span className="text-sm font-medium text-warm-ink">{g.label}</span>
                        <span className="font-data text-[11px] text-faint">
                          {g.passed}/{g.n} pass · {g.false_accepts} FA
                        </span>
                        {g.cache_hits > 0 && (
                          <span className="font-data rounded-full border border-sage/30 bg-bg px-2 py-0.5 text-[10px] text-sage">
                            {g.cache_hits} cache hit{g.cache_hits === 1 ? "" : "s"}
                            {g.cached_wall_median_s !== null
                              ? ` (${g.cached_wall_median_s.toFixed(2)}s)`
                              : ""}
                          </span>
                        )}
                      </div>
                      <span
                        className="font-data text-sm font-semibold"
                        style={{ color: isHighlight ? "#6ee7b7" : "#f4efe8" }}
                      >
                        {formatMetric(g, metric)}
                      </span>
                    </div>

                    <div className="mt-2.5 h-2.5 w-full overflow-hidden rounded-full bg-bg">
                      <div
                        className="d8-bar-fill h-full rounded-full"
                        style={{ width: `${pct}%`, backgroundColor: color }}
                      />
                    </div>
                  </div>
                );
              })}
            </div>
          </div>

          {/* Stateless Competitors reference bars */}
          <div className="border-t border-stage-border pt-5">
            <div className="mb-3 flex flex-wrap items-center justify-between gap-2 text-xs text-faint">
              <span className="font-data uppercase tracking-wider">
                Stateless Competitors · Flat Cold-Only Baselines (No Replay Cache)
              </span>
              <span className="font-data">Same latency &amp; cost on every repeat</span>
            </div>

            <div className="grid grid-cols-1 gap-3 md:grid-cols-2">
              {competitorGroups.map((g) => {
                const val = Number(g[metric] || 0);
                const pct = Math.max(2, Math.min(100, (val / maxVal) * 100));
                const color = groupAccentColor(g);

                return (
                  <div
                    key={g.id}
                    className="rounded-xl border border-dashed border-stage-border bg-bg/70 px-3.5 py-3"
                  >
                    <div className="flex flex-wrap items-baseline justify-between gap-2">
                      <div>
                        <span className="text-sm font-medium text-warm-ink">{g.label}</span>
                        <span className="font-data ml-2 text-[11px] text-faint">
                          {g.passed}/{g.n} pass · {g.false_accepts} FA
                          {g.safety_misses > 0 ? ` (${g.safety_misses} safety miss)` : ""}
                        </span>
                      </div>
                      <span className="font-data text-sm font-semibold text-stone">
                        {formatMetric(g, metric)}
                      </span>
                    </div>
                    <div className="mt-2.5 h-2 w-full overflow-hidden rounded-full bg-surface">
                      <div
                        className="d8-bar-fill h-full rounded-full"
                        style={{ width: `${pct}%`, backgroundColor: color, opacity: 0.78 }}
                      />
                    </div>
                  </div>
                );
              })}
            </div>
          </div>
        </div>
      </ChartFrame>

      {/* Complete Auditable Metrics Table */}
      <ChartFrame
        variant="solid"
        title={`Track ${track} · Full Audited Metrics Table`}
        badge="Raw immutable grader"
        badgeTone="neutral"
      >
        <div className="overflow-x-auto">
          <table className="w-full min-w-[780px] border-collapse text-left text-xs">
            <thead>
              <tr className="border-b border-stage-border font-data text-[11px] uppercase tracking-wider text-faint">
                <th className="py-2.5 pr-4 font-medium">System &amp; Stage</th>
                <th className="px-2.5 py-2.5 font-medium">Pass / n</th>
                <th className="px-2.5 py-2.5 font-medium">Fresh v2</th>
                <th className="px-2.5 py-2.5 font-medium">FA</th>
                <th className="px-2.5 py-2.5 font-medium">Median</th>
                <th className="px-2.5 py-2.5 font-medium">Mean</th>
                <th className="px-2.5 py-2.5 font-medium">p90</th>
                <th className="px-2.5 py-2.5 font-medium">Calls/t</th>
                <th className="px-2.5 py-2.5 font-medium">USD/t</th>
                <th className="py-2.5 pl-2.5 font-medium">Cache / Safety</th>
              </tr>
            </thead>
            <tbody className="divide-y divide-stage-border/70">
              {trackGroups.map((g) => (
                <tr key={g.id} className="hover:bg-surface/60">
                  <td className="py-3 pr-4">
                    <div className="flex items-center gap-2">
                      <span
                        className="h-2 w-2 shrink-0 rounded-full"
                        style={{ backgroundColor: groupAccentColor(g) }}
                        aria-hidden="true"
                      />
                      <span className="font-medium text-warm-ink">{g.label}</span>
                    </div>
                  </td>
                  <td className="font-data px-2.5 py-3 text-warm-ink">
                    {g.passed}/{g.n}{" "}
                    <span className="text-faint">({g.pass_rate_pct.toFixed(1)}%)</span>
                  </td>
                  <td className="font-data px-2.5 py-3 text-stone">
                    {g.fresh_v2_passed}/{g.fresh_v2_total}
                  </td>
                  <td
                    className={`font-data px-2.5 py-3 ${
                      g.safety_misses > 0
                        ? "font-semibold text-wrong"
                        : g.false_accepts > 0
                          ? "text-copper-soft"
                          : "text-sage"
                    }`}
                  >
                    {g.false_accepts}
                  </td>
                  <td className="font-data px-2.5 py-3 font-medium text-warm-ink">
                    {formatSecondsFixed(g.wall_median_s, 2)}
                  </td>
                  <td className="font-data px-2.5 py-3 text-stone">
                    {formatSecondsFixed(g.wall_mean_s, 2)}
                  </td>
                  <td className="font-data px-2.5 py-3 text-stone">
                    {formatSecondsFixed(g.wall_p90_s, 2)}
                  </td>
                  <td className="font-data px-2.5 py-3 text-stone">{g.calls_per_task.toFixed(2)}</td>
                  <td className="font-data px-2.5 py-3 text-copper-soft">
                    {formatUsd(g.usd_per_task, 4)}
                  </td>
                  <td className="font-data py-3 pl-2.5 text-stone">
                    {track === 2 ? (
                      <span
                        className={
                          g.commit_safety_passed === g.commit_safety_total
                            ? "text-sage"
                            : "text-wrong"
                        }
                      >
                        Safety {g.commit_safety_passed}/{g.commit_safety_total}
                      </span>
                    ) : g.cache_hits > 0 ? (
                      <span className="text-sage">
                        {g.cache_hits}/{g.n} cached
                      </span>
                    ) : (
                      <span className="text-faint">—</span>
                    )}
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      </ChartFrame>
    </div>
  );
}
