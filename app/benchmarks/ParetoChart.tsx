"use client";

import { useMemo, useState } from "react";
import { ChartFrame } from "@/components/ChartFrame";
import { formatSecondsFixed, formatUsd } from "@/lib/format";
import {
  armDisplayName,
  groupAccentColor,
  modeDisplayName,
  type GroupSummary,
} from "./types";

interface ParetoChartProps {
  track: 1 | 2;
  groups: GroupSummary[];
}

const SVG_W = 680;
const SVG_H = 380;
const PAD_L = 62;
const PAD_R = 32;
const PAD_T = 28;
const PAD_B = 54;
const PLOT_W = SVG_W - PAD_L - PAD_R;
const PLOT_H = SVG_H - PAD_T - PAD_B;

export function ParetoChart({ track, groups }: ParetoChartProps) {
  const [xScaleMode, setXScaleMode] = useState<"log" | "linear">("log");
  const [filterMode, setFilterMode] = useState<"all" | "atlas" | "competitors">("all");
  const [selectedId, setSelectedId] = useState<string | null>(null);

  const trackGroups = useMemo(
    () => groups.filter((g) => g.track === track),
    [groups, track],
  );

  const visibleGroups = useMemo(() => {
    if (filterMode === "atlas") return trackGroups.filter((g) => g.family === "atlas");
    if (filterMode === "competitors") return trackGroups.filter((g) => g.family === "competitor");
    return trackGroups;
  }, [trackGroups, filterMode]);

  const activeGroup = useMemo(() => {
    if (selectedId) {
      const found = visibleGroups.find((g) => g.id === selectedId);
      if (found) return found;
    }
    // Default focus on the flagship warm arm for each track
    const preferredId = track === 1 ? "T1:atlas_direct:warm" : "T2:compass_mcp:warm";
    return visibleGroups.find((g) => g.id === preferredId) ?? visibleGroups[0] ?? null;
  }, [selectedId, visibleGroups, track]);

  const maxWall = useMemo(() => {
    const m = Math.max(...trackGroups.map((g) => g.wall_median_s), 10);
    return track === 1 ? Math.max(40, Math.ceil(m / 10) * 10) : Math.max(60, Math.ceil(m / 10) * 10);
  }, [trackGroups, track]);

  const minWallLog = track === 1 ? 0.8 : 4;
  const maxWallLog = track === 1 ? 50 : 80;

  const xPos = (wallS: number): number => {
    if (xScaleMode === "log") {
      const clamped = Math.max(minWallLog, Math.min(maxWallLog, wallS));
      const frac =
        (Math.log10(clamped) - Math.log10(minWallLog)) /
        (Math.log10(maxWallLog) - Math.log10(minWallLog));
      return PAD_L + frac * PLOT_W;
    }
    const clamped = Math.max(0, Math.min(maxWall, wallS));
    return PAD_L + (clamped / maxWall) * PLOT_W;
  };

  const yPos = (passPct: number): number => {
    const clamped = Math.max(0, Math.min(100, passPct));
    return PAD_T + PLOT_H - (clamped / 100) * PLOT_H;
  };

  const bubbleRadius = (usdPerTask: number): number => {
    const maxUsd = track === 1 ? 0.05 : 0.2;
    const norm = Math.sqrt(Math.max(0, Math.min(1, usdPerTask / maxUsd)));
    return 9 + norm * 16;
  };

  const xTicks =
    xScaleMode === "log"
      ? track === 1
        ? [1, 2, 5, 10, 20, 40]
        : [5, 10, 20, 40, 60]
      : track === 1
        ? [0, 10, 20, 30, 40]
        : [0, 15, 30, 45, 60];

  const yTicks = [0, 25, 50, 75, 100];

  // Connecting trajectory arrow for Atlas progression (Cold -> Warm)
  const atlasLinePoints = useMemo(() => {
    if (filterMode === "competitors") return [];
    if (track === 1) {
      const order = ["cold", "mapped_new", "shape", "warm"];
      return order
        .map((m) => trackGroups.find((g) => g.arm === "atlas_direct" && g.mode === m))
        .filter((g): g is GroupSummary => Boolean(g));
    }
    const cmcpCold = trackGroups.find((g) => g.arm === "compass_mcp" && g.mode === "cold");
    const cmcpWarm = trackGroups.find((g) => g.arm === "compass_mcp" && g.mode === "warm");
    return cmcpCold && cmcpWarm ? [cmcpCold, cmcpWarm] : [];
  }, [track, trackGroups, filterMode]);

  const headerControls = (
    <div className="flex flex-wrap items-center gap-2">
      <div
        className="inline-flex rounded-full border border-stage-border bg-bg p-0.5 text-[11px]"
        role="group"
        aria-label="Latency axis scale"
      >
        <button
          type="button"
          aria-pressed={xScaleMode === "log"}
          onClick={() => setXScaleMode("log")}
          className={`rounded-full px-2.5 py-1 font-medium transition-colors ${
            xScaleMode === "log" ? "bg-surface-2 text-warm-ink" : "text-faint hover:text-stone"
          }`}
        >
          Log time
        </button>
        <button
          type="button"
          aria-pressed={xScaleMode === "linear"}
          onClick={() => setXScaleMode("linear")}
          className={`rounded-full px-2.5 py-1 font-medium transition-colors ${
            xScaleMode === "linear" ? "bg-surface-2 text-warm-ink" : "text-faint hover:text-stone"
          }`}
        >
          Linear
        </button>
      </div>

      <div
        className="inline-flex rounded-full border border-stage-border bg-bg p-0.5 text-[11px]"
        role="group"
        aria-label="Filter arms"
      >
        {(
          [
            ["all", "All"],
            ["atlas", "Atlas stack"],
            ["competitors", "Stateless"],
          ] as const
        ).map(([val, lbl]) => (
          <button
            key={val}
            type="button"
            aria-pressed={filterMode === val}
            onClick={() => setFilterMode(val)}
            className={`rounded-full px-2.5 py-1 font-medium transition-colors ${
              filterMode === val ? "bg-surface-2 text-warm-ink" : "text-faint hover:text-stone"
            }`}
          >
            {lbl}
          </button>
        ))}
      </div>
    </div>
  );

  const srTable = (
    <table>
      <caption>
        Track {track} Pareto frontier: median wall time vs verified pass rate and mean USD per task
      </caption>
      <thead>
        <tr>
          <th scope="col">Series</th>
          <th scope="col">Pass / n</th>
          <th scope="col">Pass rate</th>
          <th scope="col">Median s</th>
          <th scope="col">Mean USD / task</th>
          <th scope="col">False accepts</th>
        </tr>
      </thead>
      <tbody>
        {visibleGroups.map((g) => (
          <tr key={g.id}>
            <td>{g.label}</td>
            <td>
              {g.passed}/{g.n}
            </td>
            <td>{g.pass_rate_pct.toFixed(1)}%</td>
            <td>{formatSecondsFixed(g.wall_median_s, 2)}</td>
            <td>{formatUsd(g.usd_per_task, 4)}</td>
            <td>{g.false_accepts}</td>
          </tr>
        ))}
      </tbody>
    </table>
  );

  return (
    <ChartFrame
      variant="solid"
      title={
        track === 1
          ? "Track 1 · Speed vs Verified Pass Rate (Pareto Frontier)"
          : "Track 2 · Multi-Step Speed vs Verified Pass Rate"
      }
      badge="Bubble size = USD / task"
      badgeTone="copper"
      headerRight={headerControls}
      srTable={srTable}
      caption={
        track === 1
          ? "Top-left is better (faster median latency, higher verified pass rate, smaller cost bubble). Dashed trajectory traces Atlas Direct from Cold first contact to Exact Warm replay (1.16 s median; 0.58 s on cached hits). Stateless competitors have no replay cache and remain fixed at their cold points."
          : "Top-left is better. CompassMCP drops 6.65× from Cold (47.50 s) to Warm (7.15 s), beating both stateless Browser-Use (8.12 s) and Playwright MCP (9.66 s). Note: Compass and CompassMCP also pass 2/2 commit-safety gates whereas both stateless competitors fail 0/2."
      }
    >
      <div className="grid grid-cols-1 gap-6 lg:grid-cols-[minmax(0,1fr)_280px] lg:items-start">
        {/* Interactive SVG Scatter */}
        <div className="min-w-0">
          <svg
            viewBox={`0 0 ${SVG_W} ${SVG_H}`}
            className="h-auto w-full select-none"
            role="img"
            aria-label={`Track ${track} interactive Pareto scatter plot of median wall time versus verified pass rate`}
          >
            <defs>
              <linearGradient id={`pareto-corner-${track}`} x1="0" y1="0" x2="1" y2="1">
                <stop offset="0%" stopColor="#6ee7b7" stopOpacity="0.14" />
                <stop offset="65%" stopColor="#6ee7b7" stopOpacity="0.02" />
                <stop offset="100%" stopColor="#6ee7b7" stopOpacity="0" />
              </linearGradient>
              <marker
                id={`arrow-warm-${track}`}
                viewBox="0 0 10 10"
                refX="7"
                refY="5"
                markerWidth="6"
                markerHeight="6"
                orient="auto-start-reverse"
              >
                <path d="M 0 1 L 8 5 L 0 9 z" fill="#e87a48" fillOpacity="0.8" />
              </marker>
            </defs>

            {/* Ideal corner subtle glow */}
            <rect
              x={PAD_L}
              y={PAD_T}
              width={PLOT_W * 0.44}
              height={PLOT_H * 0.45}
              rx={10}
              fill={`url(#pareto-corner-${track})`}
            />
            <text
              x={PAD_L + 12}
              y={PAD_T + 20}
              fill="#6ee7b7"
              fillOpacity="0.85"
              fontSize="11"
              className="font-data"
            >
              ↖ Better: faster &amp; more accurate
            </text>

            {/* Horizontal grid lines */}
            {yTicks.map((t) => {
              const y = yPos(t);
              return (
                <g key={`y-${t}`}>
                  <line
                    x1={PAD_L}
                    x2={PAD_L + PLOT_W}
                    y1={y}
                    y2={y}
                    stroke="#2a231d"
                    strokeDasharray={t === 0 ? undefined : "3 4"}
                    strokeWidth="1"
                  />
                  <text
                    x={PAD_L - 10}
                    y={y + 4}
                    textAnchor="end"
                    fill="#8a8177"
                    fontSize="11"
                    className="font-data"
                  >
                    {t}%
                  </text>
                </g>
              );
            })}

            {/* Vertical grid lines */}
            {xTicks.map((t) => {
              const x = xPos(t);
              return (
                <g key={`x-${t}`}>
                  <line
                    x1={x}
                    x2={x}
                    y1={PAD_T}
                    y2={PAD_T + PLOT_H}
                    stroke="#2a231d"
                    strokeDasharray="3 4"
                    strokeWidth="1"
                  />
                  <text
                    x={x}
                    y={PAD_T + PLOT_H + 20}
                    textAnchor="middle"
                    fill="#8a8177"
                    fontSize="11"
                    className="font-data"
                  >
                    {t}s
                  </text>
                </g>
              );
            })}

            {/* Axis labels */}
            <text
              x={PAD_L + PLOT_W / 2}
              y={SVG_H - 10}
              textAnchor="middle"
              fill="#a89f95"
              fontSize="12"
            >
              Median Wall Time ({xScaleMode === "log" ? "log scale, " : ""}seconds — lower is faster)
            </text>
            <text
              x={16}
              y={PAD_T + PLOT_H / 2}
              textAnchor="middle"
              fill="#a89f95"
              fontSize="12"
              transform={`rotate(-90 16 ${PAD_T + PLOT_H / 2})`}
            >
              Verified Pass Rate (%)
            </text>

            {/* Warm replay progression trajectory */}
            {atlasLinePoints.length >= 2 && (
              <polyline
                fill="none"
                stroke="#e87a48"
                strokeOpacity="0.55"
                strokeWidth="2"
                strokeDasharray="5 4"
                markerEnd={`url(#arrow-warm-${track})`}
                points={atlasLinePoints
                  .map((p) => `${xPos(p.wall_median_s).toFixed(1)},${yPos(p.pass_rate_pct).toFixed(1)}`)
                  .join(" ")}
              />
            )}

            {/* Data bubbles */}
            {visibleGroups.map((g) => {
              const cx = xPos(g.wall_median_s);
              const cy = yPos(g.pass_rate_pct);
              const r = bubbleRadius(g.usd_per_task);
              const color = groupAccentColor(g);
              const isSelected = activeGroup?.id === g.id;

              // Smart label offset so closely spaced points never collide
              let dy = -r - 8;
              let dx = 0;
              let anchor: "start" | "middle" | "end" = "middle";
              if (g.id === "T1:atlas_direct:cold") {
                dy = r + 15;
              } else if (g.id === "T1:atlas_direct:shape") {
                dy = -r - 8;
              } else if (g.id === "T1:playwright_mcp:cold") {
                dx = r + 7;
                dy = 4;
                anchor = "start";
              } else if (g.id === "T1:browser_use:cold") {
                dx = r + 7;
                dy = -4;
                anchor = "start";
              } else if (g.id === "T1:atlas_direct:warm") {
                dx = r + 8;
                dy = 4;
                anchor = "start";
              } else if (g.id === "T2:compass:cold") {
                dy = -r - 8;
                anchor = "end";
                dx = 14;
              } else if (g.id === "T2:compass:warm") {
                dy = r + 16;
                anchor = "end";
                dx = 16;
              } else if (g.id === "T2:compass_mcp:cold") {
                dy = r + 16;
                anchor = "middle";
              } else if (g.id === "T2:browser_use:cold") {
                dy = -r - 8;
                anchor = "end";
              } else if (g.id === "T2:playwright_mcp:cold") {
                dy = -r - 8;
                anchor = "start";
              }

              const shortLabel =
                g.stateless
                  ? armDisplayName(g.arm)
                  : `${armDisplayName(g.arm)} · ${modeDisplayName(g.mode)}`;

              return (
                <g
                  key={g.id}
                  tabIndex={0}
                  role="button"
                  aria-label={`${g.label}: ${g.passed} of ${g.n} passed, ${g.wall_median_s.toFixed(2)} seconds median, ${formatUsd(g.usd_per_task, 4)} per task`}
                  onClick={() => setSelectedId(g.id)}
                  onMouseEnter={() => setSelectedId(g.id)}
                  onFocus={() => setSelectedId(g.id)}
                  onKeyDown={(e) => {
                    if (e.key === "Enter" || e.key === " ") {
                      e.preventDefault();
                      setSelectedId(g.id);
                    }
                  }}
                  className="cursor-pointer outline-none"
                >
                  {isSelected && (
                    <circle
                      cx={cx}
                      cy={cy}
                      r={r + 5}
                      fill="none"
                      stroke={color}
                      strokeOpacity="0.65"
                      strokeWidth="1.5"
                    />
                  )}
                  <circle
                    cx={cx}
                    cy={cy}
                    r={r}
                    fill={color}
                    fillOpacity={isSelected ? 0.42 : 0.25}
                    stroke={color}
                    strokeWidth={isSelected ? 2.5 : 1.75}
                    strokeDasharray={g.stateless ? "3 2" : undefined}
                  />
                  <circle cx={cx} cy={cy} r={2.5} fill={color} />
                  <text
                    x={cx + dx}
                    y={cy + dy}
                    textAnchor={anchor}
                    fill={isSelected ? "#f4efe8" : "#a89f95"}
                    fontSize="11"
                    fontWeight={isSelected ? 600 : 400}
                  >
                    {shortLabel}
                  </text>
                </g>
              );
            })}
          </svg>
        </div>

        {/* Interactive Inspector Card */}
        {activeGroup && (
          <div className="rounded-2xl border border-stage-border bg-surface p-4">
            <div className="flex items-start justify-between gap-2">
              <div>
                <p className="font-data text-[11px] uppercase tracking-wider text-faint">
                  {activeGroup.stateless ? "Stateless baseline" : "Atlas / Compass"}
                </p>
                <h3 className="mt-0.5 text-[15px] font-semibold text-warm-ink">
                  {activeGroup.label}
                </h3>
              </div>
              <span
                className="mt-1 h-3 w-3 shrink-0 rounded-full"
                style={{ backgroundColor: groupAccentColor(activeGroup) }}
                aria-hidden="true"
              />
            </div>
            <p className="mt-1.5 text-xs leading-relaxed text-stone">{activeGroup.subtitle}</p>

            <dl className="mt-4 grid grid-cols-2 gap-3 border-t border-stage-border pt-3.5 text-xs">
              <div>
                <dt className="text-faint">Verified Pass</dt>
                <dd className="font-data mt-0.5 text-sm font-semibold text-warm-ink">
                  {activeGroup.passed}/{activeGroup.n}{" "}
                  <span className="font-normal text-stone">({activeGroup.pass_rate_pct.toFixed(1)}%)</span>
                </dd>
              </div>
              <div>
                <dt className="text-faint">Median Wall</dt>
                <dd className="font-data mt-0.5 text-sm font-semibold text-sage">
                  {formatSecondsFixed(activeGroup.wall_median_s, 2)}
                </dd>
              </div>
              <div>
                <dt className="text-faint">Mean / p90</dt>
                <dd className="font-data mt-0.5 text-warm-ink">
                  {activeGroup.wall_mean_s.toFixed(1)}s / {activeGroup.wall_p90_s.toFixed(1)}s
                </dd>
              </div>
              <div>
                <dt className="text-faint">Mean API Cost</dt>
                <dd className="font-data mt-0.5 text-copper-soft">
                  {formatUsd(activeGroup.usd_per_task, 4)}/task
                </dd>
              </div>
              <div>
                <dt className="text-faint">LLM Calls</dt>
                <dd className="font-data mt-0.5 text-warm-ink">
                  {activeGroup.calls_per_task.toFixed(2)}/task
                </dd>
              </div>
              <div>
                <dt className="text-faint">False Accepts</dt>
                <dd
                  className={`font-data mt-0.5 font-medium ${
                    activeGroup.safety_misses > 0
                      ? "text-wrong"
                      : activeGroup.false_accepts > 0
                        ? "text-copper-soft"
                        : "text-sage"
                  }`}
                >
                  {activeGroup.false_accepts}
                  {activeGroup.safety_misses > 0 ? ` (${activeGroup.safety_misses} safety)` : ""}
                </dd>
              </div>
            </dl>

            {activeGroup.cache_hits > 0 && (
              <div className="mt-3.5 rounded-xl border border-sage/30 bg-bg/70 px-3 py-2 text-[11px] leading-relaxed text-stone">
                <span className="font-data font-medium text-sage">
                  {activeGroup.cache_hits}/{activeGroup.n} cache/plan hits
                </span>
                {activeGroup.cached_wall_median_s !== null && (
                  <>
                    {" "}
                    · cached median{" "}
                    <span className="font-data text-warm-ink">
                      {activeGroup.cached_wall_median_s.toFixed(2)} s
                    </span>
                    {activeGroup.cached_usd_mean !== null && (
                      <>
                        {" "}
                        at{" "}
                        <span className="font-data text-sage">
                          {formatUsd(activeGroup.cached_usd_mean, 4)}
                        </span>
                      </>
                    )}
                  </>
                )}
              </div>
            )}

            {track === 2 && (
              <div className="mt-3 flex items-center justify-between rounded-xl border border-stage-border bg-bg/60 px-3 py-2 text-[11px]">
                <span className="text-stone">Commit Safety Gate</span>
                <span
                  className={`font-data font-semibold ${
                    activeGroup.commit_safety_passed === activeGroup.commit_safety_total
                      ? "text-sage"
                      : "text-wrong"
                  }`}
                >
                  {activeGroup.commit_safety_passed}/{activeGroup.commit_safety_total}
                </span>
              </div>
            )}

            <p className="mt-3 text-[11px] text-faint">
              Hover or click any bubble on the plot to inspect its full distribution.
            </p>
          </div>
        )}
      </div>
    </ChartFrame>
  );
}
