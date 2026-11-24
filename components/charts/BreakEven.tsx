"use client";

import { useRef, useState, type PointerEvent } from "react";
import type { AtlasStats } from "@/lib/stats";
import { formatSecondsFixed, formatUsd } from "@/lib/format";
import { ChartFrame } from "../ChartFrame";

interface BreakEvenProps {
  data: AtlasStats["breakeven"];
}

// Pure layout geometry constants — identical 1..24 axis on desktop and mobile so slider never clamps.
const X_MIN = 1;
const X_MAX = 24;
const Y_MAX = 210;
const Y_TICKS = [0, 50, 100, 150, 200];
const X_TICKS_DESKTOP = [1, 4, 8, 12, 16, 20, 24];
const X_TICKS_MOBILE = [1, 6, 12, 18, 24];

interface PlotGeometry {
  viewW: number;
  viewH: number;
  plotX0: number;
  plotX1: number;
  plotY0: number;
  plotY1: number;
  fontSize: string;
  compactLabels: boolean;
}

const DESK_GEO: PlotGeometry = {
  viewW: 540,
  viewH: 296,
  plotX0: 46,
  plotX1: 508,
  plotY0: 22,
  plotY1: 246,
  fontSize: "10",
  compactLabels: false,
};

// Matches ~308px rendered width on a 390px phone so every label stays >= 11.5px effective.
const MOB_GEO: PlotGeometry = {
  viewW: 308,
  viewH: 252,
  plotX0: 42,
  plotX1: 296,
  plotY0: 24,
  plotY1: 198,
  fontSize: "11.5",
  compactLabels: true,
};

export function BreakEven({ data }: BreakEvenProps) {
  const [taskN, setTaskN] = useState<number>(data.timeCrossingTask);
  const draggingRef = useRef(false);

  const atlasAt = (n: number) => data.firstContactS + data.perTaskAtlasS * (n - 1);
  const baselineAt = (n: number) => data.perTaskBaselineS * n;

  const atlasVal = atlasAt(taskN);
  const baseVal = baselineAt(taskN);
  const delta = baseVal - atlasVal;

  const updateFromPointer = (e: PointerEvent<SVGSVGElement>, geo: PlotGeometry) => {
    const rect = e.currentTarget.getBoundingClientRect();
    const svgX = ((e.clientX - rect.left) / rect.width) * geo.viewW;
    const t = (svgX - geo.plotX0) / (geo.plotX1 - geo.plotX0);
    const rawN = Math.round(X_MIN + t * (X_MAX - X_MIN));
    const clamped = Math.max(X_MIN, Math.min(X_MAX, rawN));
    setTaskN(clamped);
  };

  const renderSvg = (xTicks: number[], idSuffix: string, geo: PlotGeometry) => {
    const plotW = geo.plotX1 - geo.plotX0;
    const plotH = geo.plotY1 - geo.plotY0;
    const xPos = (n: number) => geo.plotX0 + ((n - X_MIN) / (X_MAX - X_MIN)) * plotW;
    const yPos = (s: number) => geo.plotY1 - (Math.min(Y_MAX, Math.max(0, s)) / Y_MAX) * plotH;

    const scrubX = xPos(taskN);
    const scrubAtlasY = yPos(atlasAt(taskN));
    const scrubBaseY = yPos(baselineAt(taskN));

    const atlasStartX = xPos(1);
    const atlasStartY = yPos(atlasAt(1));
    const atlasEndX = xPos(X_MAX);
    const atlasEndY = yPos(atlasAt(X_MAX));

    const baseStartX = xPos(1);
    const baseStartY = yPos(baselineAt(1));
    const baseEndX = xPos(X_MAX);
    const baseEndY = yPos(baselineAt(X_MAX));

    const crossX = xPos(data.timeCrossingTask);
    const crossY = yPos(atlasAt(data.timeCrossingTask));
    const costX = xPos(data.costCrossingTask);

    return (
      <svg
        viewBox={`0 0 ${geo.viewW} ${geo.viewH}`}
        width="100%"
        role="img"
        aria-labelledby={`be-title-${idSuffix} be-desc-${idSuffix}`}
        className="block w-full select-none touch-none"
        onPointerDown={(e) => {
          draggingRef.current = true;
          e.currentTarget.setPointerCapture(e.pointerId);
          updateFromPointer(e, geo);
        }}
        onPointerMove={(e) => {
          if (draggingRef.current) {
            updateFromPointer(e, geo);
          }
        }}
        onPointerUp={() => {
          draggingRef.current = false;
        }}
        onPointerCancel={() => {
          draggingRef.current = false;
        }}
      >
        <title id={`be-title-${idSuffix}`}>
          Indicative break-even curve on one site (Wolfram)
        </title>
        <desc id={`be-desc-${idSuffix}`}>
          Cumulative wall time over tasks {X_MIN} to {X_MAX}. Atlas starts at{" "}
          {formatSecondsFixed(data.firstContactS, 1)} first contact and adds{" "}
          {formatSecondsFixed(data.perTaskAtlasS, 2)} per task; no-map baseline adds{" "}
          {formatSecondsFixed(data.perTaskBaselineS, 1)} per task. Time break-even near task{" "}
          {data.timeCrossingTask}; cost break-even near task {data.costCrossingTask}.
        </desc>

        {/* Y gridlines & labels */}
        {Y_TICKS.map((tick) => {
          const ty = yPos(tick);
          return (
            <g key={`y-${idSuffix}-${tick}`}>
              <line x1={geo.plotX0} y1={ty} x2={geo.plotX1} y2={ty} stroke="#2A231D" strokeWidth="1" />
              <text
                x={geo.plotX0 - 6}
                y={ty + 4}
                textAnchor="end"
                fill="#8A8177"
                fontSize={geo.fontSize}
                fontFamily="var(--font-plex), monospace"
              >
                {tick}s
              </text>
            </g>
          );
        })}

        {/* X gridlines & labels */}
        {xTicks.map((tick) => {
          const tx = xPos(tick);
          return (
            <g key={`x-${idSuffix}-${tick}`}>
              <line x1={tx} y1={geo.plotY0} x2={tx} y2={geo.plotY1} stroke="#2A231D" strokeWidth="1" />
              <text
                x={tx}
                y={geo.plotY1 + 17}
                textAnchor="middle"
                fill="#8A8177"
                fontSize={geo.fontSize}
                fontFamily="var(--font-plex), monospace"
              >
                {tick}
              </text>
            </g>
          );
        })}

        <text
          x={(geo.plotX0 + geo.plotX1) / 2}
          y={geo.viewH - 10}
          textAnchor="middle"
          fill="#8A8177"
          fontSize={geo.fontSize}
          fontFamily="var(--font-plex), monospace"
        >
          tasks on site (n)
        </text>

        {/* Cost break-even x-axis tick */}
        <g>
          <line
            x1={costX}
            y1={geo.plotY1 - 6}
            x2={costX}
            y2={geo.plotY1 + 5}
            stroke="#6EE7B7"
            strokeWidth="1.5"
          />
          <text
            x={costX + 6}
            y={geo.plotY1 - 10}
            fill="#6EE7B7"
            fontSize={geo.fontSize}
            fontFamily="var(--font-plex), monospace"
          >
            {geo.compactLabels
              ? `cost ≈ task ${data.costCrossingTask}`
              : `cost break-even ≈ task ${data.costCrossingTask}`}
          </text>
        </g>

        {/* Baseline cumulative line (stone-grey) */}
        <line
          x1={baseStartX}
          y1={baseStartY}
          x2={baseEndX}
          y2={baseEndY}
          stroke="#8A8177"
          strokeWidth="2"
        />

        {/* Atlas cumulative reuse line (copper) */}
        <line
          x1={atlasStartX}
          y1={atlasStartY}
          x2={atlasEndX}
          y2={atlasEndY}
          stroke="#E87A48"
          strokeWidth="2.25"
        />

        {/* Atlas first-contact marker at n=1 */}
        <circle
          cx={atlasStartX}
          cy={atlasStartY}
          r="5"
          fill="#A89F95"
          stroke="#100D0B"
          strokeWidth="1.5"
        />
        <text
          x={atlasStartX + 6}
          y={atlasStartY + 19}
          textAnchor="start"
          fill="#A89F95"
          fontSize={geo.fontSize}
          fontFamily="var(--font-plex), monospace"
        >
          n=1: {formatSecondsFixed(data.firstContactS, 1)}
        </text>

        {/* Time crossing marker */}
        <circle cx={crossX} cy={crossY} r="4.5" fill="#F4EFE8" stroke="#100D0B" strokeWidth="1.5" />
        <text
          x={crossX - 8}
          y={crossY - 12}
          textAnchor="end"
          fill="#F4EFE8"
          fontSize={geo.fontSize}
          fontFamily="var(--font-plex), monospace"
        >
          {geo.compactLabels
            ? `time ≈ task ${data.timeCrossingTask}`
            : `time break-even ≈ task ${data.timeCrossingTask}`}
        </text>

        {/* End labels */}
        <text
          x={geo.plotX1 - 2}
          y={Math.max(14, baseEndY - 8)}
          textAnchor="end"
          fill="#8A8177"
          fontSize={geo.fontSize}
          fontFamily="var(--font-plex), monospace"
        >
          {geo.compactLabels ? "no-map" : "no-map baseline"}
        </text>
        <text
          x={geo.plotX1 - 2}
          y={atlasEndY + 17}
          textAnchor="end"
          fill="#E87A48"
          fontSize={geo.fontSize}
          fontFamily="var(--font-plex), monospace"
        >
          Atlas
        </text>

        {/* Scrubber vertical guide & dots */}
        <line
          x1={scrubX}
          y1={geo.plotY0}
          x2={scrubX}
          y2={geo.plotY1}
          stroke="#F4EFE8"
          strokeWidth="1"
          strokeDasharray="3 3"
        />
        <circle cx={scrubX} cy={scrubBaseY} r="4" fill="#8A8177" stroke="#100D0B" strokeWidth="1.5" />
        <circle
          cx={scrubX}
          cy={scrubAtlasY}
          r="4.5"
          fill={taskN === 1 ? "#A89F95" : "#E87A48"}
          stroke="#100D0B"
          strokeWidth="1.5"
        />
      </svg>
    );
  };

  const srTable = (
    <table>
      <caption>Indicative break-even cumulative wall time on Wolfram</caption>
      <thead>
        <tr>
          <th scope="col">Task n</th>
          <th scope="col">Atlas cumulative s</th>
          <th scope="col">No-map baseline cumulative s</th>
        </tr>
      </thead>
      <tbody>
        {[1, data.costCrossingTask, data.timeCrossingTask, X_MAX].map((n) => (
          <tr key={`sr-be-${n}`}>
            <td>{n}</td>
            <td>{formatSecondsFixed(atlasAt(n), 1)}</td>
            <td>{formatSecondsFixed(baselineAt(n), 1)}</td>
          </tr>
        ))}
      </tbody>
    </table>
  );

  return (
    <ChartFrame
      variant="dashed"
      title="Cumulative wall time (Wolfram)"
      badge={data.label}
      srTable={srTable}
      caption={
        <div className="space-y-1.5">
          <p>
            Matched tasks: {formatSecondsFixed(data.matchedWolfram.atlasMedianS, 1)} vs{" "}
            {formatSecondsFixed(data.matchedWolfram.baselineMedianS, 1)} on{" "}
            {data.matchedWolfram.nTasks} matched Wolfram tasks ({data.matchedWolfram.bothCorrect},{" "}
            {data.matchedWolfram.speedup} faster).
          </p>
          <p>
            Curve basis: Atlas {formatSecondsFixed(data.perTaskAtlasS, 2)}/task (
            {data.perTaskAtlasBasis}) vs baseline {formatSecondsFixed(data.perTaskBaselineS, 1)}
            /task ({data.perTaskBaselineBasis}). {data.altNote}
          </p>
          <p>
            Coverage caveat: Atlas hit its {formatUsd(data.capUsd, 2)} budget cap after all{" "}
            {data.wolframTotalRows} Wolfram rows and ran only the first row on cplusplus.com and
            lispworks.com, so only Wolfram supports an apples-to-apples comparison.
          </p>
        </div>
      }
    >
      <div className="mb-3 flex flex-wrap items-center justify-between gap-2 border-b border-stage-border pb-2.5 font-data text-xs">
        <span className="text-stone">One-off crawl vs repeated saved-script runs</span>
        <span className="text-faint">drag chart or move slider</span>
      </div>

      {/* Desktop SVG (tasks 1..24) */}
      <div className="hidden sm:block">{renderSvg(X_TICKS_DESKTOP, "desk", DESK_GEO)}</div>

      {/* Mobile SVG (tasks 1..24, dedicated viewBox so every label is >= 11.5px effective) */}
      <div className="block sm:hidden">{renderSvg(X_TICKS_MOBILE, "mob", MOB_GEO)}</div>

      {/* Keyboard-accessible slider matching exact 1..24 chart axis on every breakpoint */}
      <div className="mt-3 border-t border-stage-border pt-3.5">
        <div className="flex flex-wrap items-center justify-between gap-2 font-data text-xs">
          <label htmlFor="breakeven-scrubber" className="text-warm-ink">
            Inspect task n = {taskN}
          </label>
          <div className="flex flex-wrap gap-x-4 gap-y-1">
            <span className={taskN === 1 ? "text-stone" : "text-copper"}>
              Atlas: {formatSecondsFixed(atlasVal, 1)}
            </span>
            <span className="text-faint">Baseline: {formatSecondsFixed(baseVal, 1)}</span>
            <span className={delta >= 0 ? "text-sage" : "text-stone"}>
              {delta >= 0
                ? `Atlas saves ${formatSecondsFixed(delta, 1)}`
                : `Baseline ahead by ${formatSecondsFixed(Math.abs(delta), 1)}`}
            </span>
          </div>
        </div>
        <input
          id="breakeven-scrubber"
          type="range"
          min={X_MIN}
          max={X_MAX}
          step={1}
          value={taskN}
          onChange={(e) => setTaskN(Number(e.target.value))}
          aria-label="Select task count n on break-even curve"
          className="mt-2.5 w-full accent-[#E87A48]"
        />
      </div>
    </ChartFrame>
  );
}
