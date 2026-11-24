"use client";

import { useState } from "react";
import type { AtlasStats, HeadToHeadArm } from "@/lib/stats";
import { formatCalls, formatCi, formatRatio, formatSecondsFixed, formatUsd } from "@/lib/format";
import { RailSection } from "../Rail";
import { ChartFrame } from "../ChartFrame";

interface HeadToHeadProps {
  data: AtlasStats["headToHead"];
}

// Pure layout geometry constants (px and axis domains)
const TIME_DOMAIN_MAX = 16;
const TIME_TICKS = [0, 4, 8, 12, 16];
const COST_DOMAIN_MAX = 0.02;
const COST_TICKS = [0, 0.01, 0.02];

const DESK_LABEL_X = 4;
const DESK_TAG_X = 194;
const DESK_TIME_X0 = 224;
const DESK_TIME_W = 172;
const DESK_TIME_BRACKET_X = 544;
const DESK_DIVIDER_X = 620;
const DESK_COST_X0 = 638;
const DESK_COST_W = 176;
const DESK_COST_BRACKET_X = 890;
const DESK_ROW_Y0 = 54;
const DESK_ROW_STEP = 58;
const DESK_BAR_H = 22;

function barFill(encoding: HeadToHeadArm["encoding"]): {
  fill: string;
  stroke: string;
  strokeWidth: number;
} {
  switch (encoding) {
    case "baseline":
      return { fill: "#4A4038", stroke: "none", strokeWidth: 0 };
    case "first":
      return { fill: "#5C5046", stroke: "none", strokeWidth: 0 };
    case "adapt":
      return { fill: "rgba(232, 122, 72, 0.24)", stroke: "#E87A48", strokeWidth: 1.5 };
    case "repeat":
      return { fill: "#E87A48", stroke: "none", strokeWidth: 0 };
  }
}

export function HeadToHead({ data }: HeadToHeadProps) {
  const [mobilePanel, setMobilePanel] = useState<"time" | "cost">("time");
  const [activeId, setActiveId] = useState<HeadToHeadArm["id"]>("atlas_repeat");

  const activeArm = data.arms.find((a) => a.id === activeId) ?? data.arms[0];
  const armBu = data.arms[0];
  const armA = data.arms[1];
  const armD = data.arms[4];

  const timeScale = (s: number, width: number) =>
    Math.max(4, Math.min(width, (s / TIME_DOMAIN_MAX) * width));
  const costScale = (usd: number, width: number) =>
    Math.max(4, Math.min(width, (usd / COST_DOMAIN_MAX) * width));

  const row0CenterY = DESK_ROW_Y0 + DESK_BAR_H / 2;
  const row4CenterY = DESK_ROW_Y0 + 4 * DESK_ROW_STEP + DESK_BAR_H / 2;

  const panelId = "h2h-phase-panel";

  const mobileToggle = (
    <div
      className="inline-flex rounded-full border border-stage-border bg-bg p-1 md:hidden"
      role="group"
      aria-label="Chart metric panel"
    >
      <button
        type="button"
        aria-pressed={mobilePanel === "time"}
        onClick={() => setMobilePanel("time")}
        className={`rounded-full px-3 py-1 text-xs font-medium ${
          mobilePanel === "time" ? "bg-surface-2 text-warm-ink" : "text-faint"
        }`}
      >
        Time
      </button>
      <button
        type="button"
        aria-pressed={mobilePanel === "cost"}
        onClick={() => setMobilePanel("cost")}
        className={`rounded-full px-3 py-1 text-xs font-medium ${
          mobilePanel === "cost" ? "bg-surface-2 text-warm-ink" : "text-faint"
        }`}
      >
        Cost
      </button>
    </div>
  );

  const srTable = (
    <table>
      <caption>
        Head-to-head on tuned dev3 set ({data.model}, {data.date})
      </caption>
      <thead>
        <tr>
          <th scope="col">Arm</th>
          <th scope="col">Pass / n</th>
          <th scope="col">95% CI</th>
          <th scope="col">Wrong</th>
          <th scope="col">Median s</th>
          <th scope="col">Mean s</th>
          <th scope="col">p90 s</th>
          <th scope="col">USD / task</th>
          <th scope="col">Calls / task</th>
        </tr>
      </thead>
      <tbody>
        {data.arms.map((arm) => (
          <tr key={arm.id}>
            <td>{arm.arm}</td>
            <td>{formatRatio(arm.pass, arm.n)}</td>
            <td>{arm.ci95 ? formatCi(arm.ci95) : "—"}</td>
            <td>{arm.wrong}</td>
            <td>{formatSecondsFixed(arm.medianS, 1)}</td>
            <td>{arm.meanS !== undefined ? formatSecondsFixed(arm.meanS, 1) : "—"}</td>
            <td>{arm.p90S !== undefined ? formatSecondsFixed(arm.p90S, 1) : "—"}</td>
            <td>{formatUsd(arm.usdPerTask, 4)}</td>
            <td>{arm.callsPerTask !== undefined ? arm.callsPerTask.toFixed(2) : "—"}</td>
          </tr>
        ))}
      </tbody>
    </table>
  );

  return (
    <RailSection id="benchmarks">
      <div className="max-w-[68ch]">
        <h2 className="d8-section-h2">
          About even on the first visit; the win is every repeat after.
        </h2>
        <p className="mt-3 text-base text-stone">
          On the same {armBu.n} tasks using the same model and grader, Atlas is slightly slower on
          the first visit ({formatSecondsFixed(armA.medianS, 1)} vs{" "}
          {formatSecondsFixed(armBu.medianS, 1)}, {formatRatio(armA.pass, armA.n)} vs{" "}
          {formatRatio(armBu.pass, armBu.n)}) because it writes and verifies a saved route. On exact
          repeats, it runs {data.repeatVsBrowserUseSpeedup} faster and{" "}
          {data.repeatVsBrowserUseCostRatio} cheaper than browser-use.
        </p>
        <p className="mt-2 text-sm text-faint">
          Saved route / script = the steps Atlas wrote and checked the first time, replayed later.
        </p>
      </div>

      {/* Compact details line */}
      <div className="font-data mt-5 flex flex-wrap items-center gap-2 text-xs text-faint">
        <span className="rounded-full border border-dashed border-stone/40 bg-surface px-3 py-1 text-stone">
          Tuned dev set (dev3) · not held out
        </span>
        <span className="rounded-full border border-stage-border bg-surface px-3 py-1">
          n={armBu.n} tasks on {data.dev3Sites} sites
        </span>
        <span className="rounded-full border border-stage-border bg-surface px-3 py-1">
          {data.model}
        </span>
        <span className="rounded-full border border-stage-border bg-surface px-3 py-1">
          {data.date}
        </span>
      </div>

      <ChartFrame
        className="mt-6"
        variant="dashed"
        title="Head-to-head across all four Atlas phases"
        badge="pre-built maps · tuned set"
        headerRight={mobileToggle}
        srTable={srTable}
        caption={
          <div className="space-y-1.5">
            <p>
              Same grader for both arms. Denominator n={armBu.n} counts two site-down tasks as fails
              for every arm (reworded question n={data.arms[2].n}, same question, new value n=
              {data.arms[3].n}).
            </p>
            <p>
              Pre-built maps note: first-visit timing here does not include site crawling; dev3 maps
              were built earlier by an older model-assisted pipeline (
              {formatUsd(data.prebuiltMappingUsd, 2)}, {data.prebuiltMappingMinutes} min for{" "}
              {data.prebuiltMappingSites} sites). First contact including crawl is shown in the next
              section.
            </p>
            {armD.wrongNote ? (
              <p className="text-wrong">
                * {armD.wrong} × wrong on exact repeat ({armD.phaseTag}): {armD.wrongNote}.
              </p>
            ) : null}
          </div>
        }
      >
        {/* Legend */}
        <div className="mb-4 flex flex-wrap items-center gap-x-5 gap-y-2 border-b border-stage-border pb-3.5 font-data text-xs text-faint">
          <span className="inline-flex items-center gap-2">
            <span className="inline-block h-2.5 w-3.5 rounded-full bg-baseline" aria-hidden="true" />
            browser-use / first visit
          </span>
          <span className="inline-flex items-center gap-2">
            <span
              className="inline-block h-2.5 w-3.5 rounded-full border border-copper"
              style={{ backgroundColor: "rgba(232, 122, 72, 0.24)" }}
              aria-hidden="true"
            />
            adapts saved script
          </span>
          <span className="inline-flex items-center gap-2">
            <span className="inline-block h-2.5 w-3.5 rounded-full bg-copper" aria-hidden="true" />
            exact repeat
          </span>
          <span className="inline-flex items-center gap-1.5 text-wrong">
            <span aria-hidden="true">×</span> wrong
          </span>
        </div>

        {/* Desktop paired SVG */}
        <div className="hidden md:block">
          <svg
            viewBox="0 0 980 364"
            width="100%"
            role="img"
            aria-labelledby="h2h-desktop-title h2h-desktop-desc"
            className="block w-full"
          >
            <title id="h2h-desktop-title">
              Head-to-head on tuned dev3 set: median wall time and cost per task
            </title>
            <desc id="h2h-desktop-desc">
              Paired horizontal bar chart comparing browser-use and four Atlas phases (first visit,
              reworded question, new value, exact repeat) on median seconds and USD per task. Atlas
              exact repeat is {data.repeatVsBrowserUseSpeedup} faster and{" "}
              {data.repeatVsBrowserUseCostRatio} cheaper than browser-use.
            </desc>

            <text
              x={DESK_TIME_X0}
              y={22}
              fill="#F4EFE8"
              fontSize="12"
              fontWeight="500"
              fontFamily="var(--font-plex), monospace"
            >
              Time (median s)
            </text>
            <text
              x={DESK_COST_X0}
              y={22}
              fill="#F4EFE8"
              fontSize="12"
              fontWeight="500"
              fontFamily="var(--font-plex), monospace"
            >
              Cost (USD / task)
            </text>

            <line
              x1={DESK_DIVIDER_X}
              y1={10}
              x2={DESK_DIVIDER_X}
              y2={344}
              stroke="#2A231D"
              strokeWidth="1"
            />

            {TIME_TICKS.map((tick) => {
              const tx = DESK_TIME_X0 + (tick / TIME_DOMAIN_MAX) * DESK_TIME_W;
              return (
                <g key={`t-tick-${tick}`}>
                  <line x1={tx} y1={36} x2={tx} y2={336} stroke="#2A231D" strokeWidth="1" />
                  <text
                    x={tx}
                    y={354}
                    textAnchor="middle"
                    fill="#8A8177"
                    fontSize="10.5"
                    fontFamily="var(--font-plex), monospace"
                  >
                    {tick}s
                  </text>
                </g>
              );
            })}

            {COST_TICKS.map((tick) => {
              const cx = DESK_COST_X0 + (tick / COST_DOMAIN_MAX) * DESK_COST_W;
              return (
                <g key={`c-tick-${tick}`}>
                  <line x1={cx} y1={36} x2={cx} y2={336} stroke="#2A231D" strokeWidth="1" />
                  <text
                    x={cx}
                    y={354}
                    textAnchor="middle"
                    fill="#8A8177"
                    fontSize="10.5"
                    fontFamily="var(--font-plex), monospace"
                  >
                    {tick === 0 ? "$0" : `$${tick.toFixed(2)}`}
                  </text>
                </g>
              );
            })}

            {data.arms.map((arm, idx) => {
              const y = DESK_ROW_Y0 + idx * DESK_ROW_STEP;
              const style = barFill(arm.encoding);
              const tW = timeScale(arm.medianS, DESK_TIME_W);
              const cW = costScale(arm.usdPerTask, DESK_COST_W);
              const isSelected = activeId === arm.id;
              const isMuted = activeId !== arm.id;
              const isRepeat = arm.encoding === "repeat";

              return (
                <g
                  key={arm.id}
                  tabIndex={0}
                  role="button"
                  aria-label={`Inspect ${arm.plainLabel}`}
                  onMouseEnter={() => setActiveId(arm.id)}
                  onFocus={() => setActiveId(arm.id)}
                  onClick={() => setActiveId(arm.id)}
                  onKeyDown={(e) => {
                    if (e.key === "Enter" || e.key === " ") {
                      e.preventDefault();
                      setActiveId(arm.id);
                    }
                  }}
                  style={{
                    cursor: "pointer",
                    opacity: isMuted ? 0.84 : 1,
                    transition: "opacity 120ms ease",
                  }}
                >
                  <rect
                    x={0}
                    y={y - 10}
                    width={978}
                    height={46}
                    rx={8}
                    fill={isSelected ? "rgba(244, 239, 232, 0.04)" : "transparent"}
                  />

                  <text
                    x={DESK_LABEL_X}
                    y={y + 11}
                    fill={isRepeat ? "#E87A48" : "#F4EFE8"}
                    fontSize="12.5"
                    fontWeight={isSelected || isRepeat ? "600" : "500"}
                    fontFamily="var(--font-dm-sans), sans-serif"
                  >
                    {arm.shortLabel}
                  </text>
                  {arm.phaseTag ? (
                    <g aria-hidden="true">
                      <rect
                        x={DESK_TAG_X}
                        y={y - 2}
                        width={20}
                        height={17}
                        rx={4}
                        fill="#1C1714"
                        stroke="#2A231D"
                        strokeWidth="1"
                      />
                      <text
                        x={DESK_TAG_X + 10}
                        y={y + 10}
                        textAnchor="middle"
                        fill="#8A8177"
                        fontSize="10"
                        fontFamily="var(--font-plex), monospace"
                      >
                        {arm.phaseTag}
                      </text>
                    </g>
                  ) : null}
                  <text
                    x={DESK_LABEL_X}
                    y={y + 26}
                    fill="#8A8177"
                    fontSize="10"
                    fontFamily="var(--font-plex), monospace"
                  >
                    {arm.ci95 ? `95% CI ${formatCi(arm.ci95)}` : `${arm.phaseNote} (n=${arm.n})`}
                  </text>

                  {/* Time track & bar */}
                  <rect
                    x={DESK_TIME_X0}
                    y={y}
                    width={DESK_TIME_W}
                    height={DESK_BAR_H}
                    rx={11}
                    fill="rgba(16, 13, 11, 0.8)"
                  />
                  <rect
                    x={DESK_TIME_X0}
                    y={y}
                    width={tW}
                    height={DESK_BAR_H}
                    rx={11}
                    fill={style.fill}
                    stroke={style.stroke}
                    strokeWidth={style.strokeWidth}
                  />

                  <text
                    x={DESK_TIME_X0 + tW + 10}
                    y={y + 10}
                    fill={isRepeat ? "#E87A48" : "#F4EFE8"}
                    fontSize="11"
                    fontWeight={isRepeat ? "500" : "400"}
                    fontFamily="var(--font-plex), monospace"
                  >
                    {formatSecondsFixed(arm.medianS, 1)}, {formatRatio(arm.pass, arm.n)}
                    {arm.wrong > 0 ? <tspan fill="#DF7171"> {arm.wrong} ×*</tspan> : null}
                  </text>
                  <text
                    x={DESK_TIME_X0 + tW + 10}
                    y={y + 24}
                    fill="#8A8177"
                    fontSize="10"
                    fontFamily="var(--font-plex), monospace"
                  >
                    {arm.callsPerTask !== undefined
                      ? arm.zeroCallRows !== undefined
                        ? `${formatCalls(arm.callsPerTask)} (${arm.zeroCallRows}/${arm.n} zero-call)`
                        : formatCalls(arm.callsPerTask)
                      : "baseline"}
                  </text>

                  {/* Cost track & bar */}
                  <rect
                    x={DESK_COST_X0}
                    y={y}
                    width={DESK_COST_W}
                    height={DESK_BAR_H}
                    rx={11}
                    fill="rgba(16, 13, 11, 0.8)"
                  />
                  <rect
                    x={DESK_COST_X0}
                    y={y}
                    width={cW}
                    height={DESK_BAR_H}
                    rx={11}
                    fill={style.fill}
                    stroke={style.stroke}
                    strokeWidth={style.strokeWidth}
                  />

                  <text
                    x={DESK_COST_X0 + cW + 10}
                    y={y + 15}
                    fill={isRepeat ? "#E87A48" : "#F4EFE8"}
                    fontSize="11"
                    fontWeight={isRepeat ? "500" : "400"}
                    fontFamily="var(--font-plex), monospace"
                  >
                    {formatUsd(arm.usdPerTask, 4)}
                  </text>
                </g>
              );
            })}

            {/* Time bracket */}
            <g aria-hidden="true">
              <path
                d={`M ${DESK_TIME_BRACKET_X - 8} ${row0CenterY} H ${DESK_TIME_BRACKET_X} V ${row4CenterY} H ${DESK_TIME_BRACKET_X - 8}`}
                fill="none"
                stroke="#8A8177"
                strokeWidth="1.25"
              />
              <text
                x={DESK_TIME_BRACKET_X + 8}
                y={(row0CenterY + row4CenterY) / 2 - 4}
                fill="#E87A48"
                fontSize="12"
                fontWeight="500"
                fontFamily="var(--font-plex), monospace"
              >
                {data.repeatVsBrowserUseSpeedup}
              </text>
              <text
                x={DESK_TIME_BRACKET_X + 8}
                y={(row0CenterY + row4CenterY) / 2 + 12}
                fill="#A89F95"
                fontSize="10.5"
                fontFamily="var(--font-plex), monospace"
              >
                faster
              </text>
            </g>

            {/* Cost bracket */}
            <g aria-hidden="true">
              <path
                d={`M ${DESK_COST_BRACKET_X - 8} ${row0CenterY} H ${DESK_COST_BRACKET_X} V ${row4CenterY} H ${DESK_COST_BRACKET_X - 8}`}
                fill="none"
                stroke="#8A8177"
                strokeWidth="1.25"
              />
              <text
                x={DESK_COST_BRACKET_X + 8}
                y={(row0CenterY + row4CenterY) / 2 - 4}
                fill="#E87A48"
                fontSize="12"
                fontWeight="500"
                fontFamily="var(--font-plex), monospace"
              >
                {data.repeatVsBrowserUseCostRatio}
              </text>
              <text
                x={DESK_COST_BRACKET_X + 8}
                y={(row0CenterY + row4CenterY) / 2 + 12}
                fill="#A89F95"
                fontSize="10.5"
                fontFamily="var(--font-plex), monospace"
              >
                cheaper
              </text>
            </g>
          </svg>
        </div>

        {/* Mobile HTML bars (all labels >= 11px effective on 390px screens) */}
        <div className="block md:hidden">
          <div className="mb-3.5 flex items-center justify-between gap-2 rounded-xl border border-copper/35 bg-bg px-3.5 py-2 font-data text-xs">
            <span className="text-stone">Exact repeat vs browser-use</span>
            <span className="font-semibold text-copper">
              {mobilePanel === "time"
                ? `${data.repeatVsBrowserUseSpeedup} faster`
                : `${data.repeatVsBrowserUseCostRatio} cheaper`}
            </span>
          </div>

          <div className="space-y-3">
            {data.arms.map((arm) => {
              const isSelected = activeId === arm.id;
              const isRepeat = arm.encoding === "repeat";
              const isAdapt = arm.encoding === "adapt";
              const widthPct =
                mobilePanel === "time"
                  ? Math.max(4, Math.min(100, (arm.medianS / TIME_DOMAIN_MAX) * 100))
                  : Math.max(4, Math.min(100, (arm.usdPerTask / COST_DOMAIN_MAX) * 100));
              const primaryVal =
                mobilePanel === "time"
                  ? formatSecondsFixed(arm.medianS, 1)
                  : formatUsd(arm.usdPerTask, 4);

              const barClass = isRepeat
                ? "bg-copper"
                : isAdapt
                  ? "border border-copper bg-copper/25"
                  : arm.encoding === "first"
                    ? "bg-[#5C5046]"
                    : "bg-baseline";

              return (
                <button
                  key={`m-${arm.id}`}
                  type="button"
                  onClick={() => setActiveId(arm.id)}
                  aria-pressed={isSelected}
                  className={`block w-full rounded-xl border p-3 text-left transition-colors ${
                    isSelected
                      ? "border-warm-ink/30 bg-surface-2"
                      : "border-stage-border bg-bg"
                  }`}
                >
                  <div className="flex items-baseline justify-between gap-2">
                    <div className="flex min-w-0 items-center gap-2">
                      <span
                        className={`text-[13px] font-medium ${
                          isRepeat ? "text-copper" : "text-warm-ink"
                        }`}
                      >
                        {arm.shortLabel}
                      </span>
                      {arm.phaseTag ? (
                        <span className="font-data rounded border border-stage-border bg-surface px-1.5 py-0.5 text-[11px] leading-none text-faint">
                          {arm.phaseTag}
                        </span>
                      ) : null}
                    </div>
                    <span
                      className={`font-data shrink-0 text-[13px] ${
                        isRepeat ? "font-medium text-copper" : "text-warm-ink"
                      }`}
                    >
                      {primaryVal}
                    </span>
                  </div>

                  <div className="mt-2 h-4 w-full overflow-hidden rounded-full bg-stage">
                    <div
                      className={`d8-bar-fill h-full rounded-full ${barClass}`}
                      style={{ width: `${widthPct}%` }}
                      aria-hidden="true"
                    />
                  </div>

                  <div className="font-data mt-1.5 flex flex-wrap items-center gap-x-3 gap-y-0.5 text-xs text-faint">
                    <span>{formatRatio(arm.pass, arm.n)} right</span>
                    {arm.callsPerTask !== undefined ? (
                      <span>{formatCalls(arm.callsPerTask)}</span>
                    ) : (
                      <span>baseline</span>
                    )}
                    {arm.ci95 ? <span>CI {formatCi(arm.ci95)}</span> : null}
                    {arm.wrong > 0 ? (
                      <span className="text-wrong">{arm.wrong} ×*</span>
                    ) : null}
                  </div>
                </button>
              );
            })}
          </div>

          <div
            className="font-data mt-2.5 flex justify-between px-1 text-[11px] text-faint"
            aria-hidden="true"
          >
            {mobilePanel === "time"
              ? TIME_TICKS.map((tick) => <span key={`mt-${tick}`}>{tick}s</span>)
              : COST_TICKS.map((tick) => (
                  <span key={`mc-${tick}`}>{tick === 0 ? "$0" : `$${tick.toFixed(2)}`}</span>
                ))}
          </div>
        </div>

        {/* Interactive phase inspector tabs with proper aria-controls */}
        <div className="mt-5 border-t border-stage-border pt-4">
          <div
            className="mb-3 flex flex-wrap gap-1.5"
            role="tablist"
            aria-label="Inspect dev3 phase details"
          >
            {data.arms.map((arm) => {
              const selected = activeId === arm.id;
              return (
                <button
                  key={`tab-${arm.id}`}
                  id={`h2h-tab-${arm.id}`}
                  type="button"
                  role="tab"
                  aria-selected={selected}
                  aria-controls={panelId}
                  onClick={() => setActiveId(arm.id)}
                  className={`inline-flex items-center gap-1.5 rounded-full border px-3 py-1.5 text-xs transition-colors ${
                    selected
                      ? "border-warm-ink/40 bg-surface-2 text-warm-ink"
                      : "border-stage-border bg-bg text-faint hover:text-stone"
                  }`}
                >
                  <span>{arm.shortLabel}</span>
                  {arm.phaseTag ? (
                    <span className="font-data rounded bg-surface px-1.5 py-0.5 text-[11px] leading-none text-faint">
                      {arm.phaseTag}
                    </span>
                  ) : null}
                </button>
              );
            })}
          </div>

          <div
            id={panelId}
            role="tabpanel"
            aria-labelledby={`h2h-tab-${activeArm.id}`}
            className="grid grid-cols-1 gap-x-6 gap-y-2.5 rounded-xl border border-stage-border bg-bg px-4 py-3.5 font-data text-xs sm:grid-cols-2 lg:grid-cols-4"
          >
            <div>
              <span className="text-faint">pass / n: </span>
              <span className="text-warm-ink">
                {formatRatio(activeArm.pass, activeArm.n)}
                {activeArm.pct !== undefined ? ` (${activeArm.pct}%)` : ""}
              </span>
            </div>
            <div>
              <span className="text-faint">95% CI: </span>
              <span className="text-warm-ink">
                {activeArm.ci95 ? formatCi(activeArm.ci95) : "not computed (subset)"}
              </span>
            </div>
            <div>
              <span className="text-faint">wrong: </span>
              <span className={activeArm.wrong > 0 ? "text-wrong" : "text-sage"}>
                {activeArm.wrong > 0 ? `${activeArm.wrong} ×` : `${activeArm.wrong}`}
              </span>
            </div>
            <div>
              <span className="text-faint">med / mean / p90: </span>
              <span className="text-warm-ink">
                {formatSecondsFixed(activeArm.medianS, 1)}
                {activeArm.meanS !== undefined
                  ? ` / ${formatSecondsFixed(activeArm.meanS, 1)}`
                  : ""}
                {activeArm.p90S !== undefined ? ` / ${formatSecondsFixed(activeArm.p90S, 1)}` : ""}
              </span>
            </div>
            {activeArm.reusedShape ? (
              <div className="sm:col-span-2">
                <span className="text-faint">reused script shape: </span>
                <span className="text-warm-ink">{activeArm.reusedShape}</span>
              </div>
            ) : null}
            {activeArm.zeroCallRows !== undefined && activeArm.zeroCallPasses !== undefined ? (
              <div className="sm:col-span-2">
                <span className="text-faint">zero-call repeats: </span>
                <span className="text-copper-soft">
                  {activeArm.zeroCallRows}/{activeArm.n} rows ({activeArm.zeroCallPasses}/
                  {activeArm.pass} passes)
                </span>
              </div>
            ) : null}
            {activeArm.wrongNote ? (
              <div className="text-wrong sm:col-span-2 lg:col-span-4">{activeArm.wrongNote}</div>
            ) : null}
            {activeArm.misses && activeArm.misses.length > 0 ? (
              <div className="text-faint sm:col-span-2 lg:col-span-4">
                misses: <span className="text-stone">{activeArm.misses.join("; ")}</span>
              </div>
            ) : null}
          </div>
        </div>

        {/* 38-up-site denominator comparison */}
        <div className="mt-4 rounded-xl border border-stage-border bg-surface px-4 py-3 text-xs">
          <p className="text-stone">
            Excluding the two down-site rows (n={data.denom38Arms[0].n} tasks whose site was up,
            same filter for every arm):
          </p>
          <div className="font-data mt-2 flex flex-wrap gap-x-6 gap-y-1.5 text-faint">
            {data.denom38Arms.map((item) => (
              <span key={item.label}>
                <span className="text-warm-ink">{item.label}:</span>{" "}
                {formatRatio(item.pass, item.n)}, {formatSecondsFixed(item.medianS, 1)},{" "}
                {formatUsd(item.usdPerTask, 4)}
                {item.wrong > 0 ? (
                  <span className="text-wrong"> ({item.wrong} × wrong)</span>
                ) : null}
              </span>
            ))}
          </div>
        </div>
      </ChartFrame>
    </RailSection>
  );
}
