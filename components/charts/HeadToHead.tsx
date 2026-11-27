"use client";

import { useState } from "react";
import type { AtlasStats, HeadToHeadArm } from "@/lib/stats";
import { formatCalls, formatRatio, formatSecondsFixed, formatUsd } from "@/lib/format";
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
const DESK_TIME_X0 = 210;
const DESK_TIME_W = 186;
const DESK_TIME_BRACKET_X = 548;
const DESK_DIVIDER_X = 622;
const DESK_COST_X0 = 640;
const DESK_COST_W = 176;
const DESK_COST_BRACKET_X = 892;
const DESK_ROW_Y0 = 54;
const DESK_ROW_STEP = 56;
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

  const armBu = data.arms[0];
  const armA = data.arms[1];
  const armD = data.arms[4];
  const d38Bu = data.denom38Arms[0];
  const d38First = data.denom38Arms[1];
  const d38Rep = data.denom38Arms[2];

  const timeScale = (s: number, width: number) =>
    Math.max(4, Math.min(width, (s / TIME_DOMAIN_MAX) * width));
  const costScale = (usd: number, width: number) =>
    Math.max(4, Math.min(width, (usd / COST_DOMAIN_MAX) * width));

  const row0CenterY = DESK_ROW_Y0 + DESK_BAR_H / 2;
  const row4CenterY = DESK_ROW_Y0 + 4 * DESK_ROW_STEP + DESK_BAR_H / 2;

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
        Head-to-head on {armBu.n} tasks ({data.model}, {data.date})
      </caption>
      <thead>
        <tr>
          <th scope="col">Arm</th>
          <th scope="col">Pass / n</th>
          <th scope="col">False accepts or wrong answers</th>
          <th scope="col">Median s</th>
          <th scope="col">Mean s</th>
          <th scope="col">p90 s</th>
          <th scope="col">USD / task</th>
          <th scope="col">Calls / task</th>
        </tr>
      </thead>
      <tbody>
        {data.arms.map((arm) => (
          <tr key={arm.id} data-benchmark-arm={arm.id}>
            <td>{arm.plainLabel}</td>
            <td>{formatRatio(arm.pass, arm.n)}</td>
            <td>{arm.wrong}</td>
            <td>{formatSecondsFixed(arm.medianS, 1)}</td>
            <td>{formatSecondsFixed(arm.meanS, 1)}</td>
            <td>{formatSecondsFixed(arm.p90S, 1)}</td>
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
          Slightly behind on the first write. {data.repeatVsBrowserUseSpeedup} faster and{" "}
          {data.repeatVsBrowserUseCostRatio} lower API cost per exact repeat.
        </h2>
        <p className="mt-3 text-base text-stone">
          On the same {armBu.n} tasks using the same model ({data.model}), Atlas first write has a{" "}
          {formatSecondsFixed(armA.medianS, 1)} median and {formatUsd(armA.usdPerTask, 4)} mean API
          cost per task, versus browser-use at {formatSecondsFixed(armBu.medianS, 1)} and{" "}
          {formatUsd(armBu.usdPerTask, 4)}; pass counts are {formatRatio(armA.pass, armA.n)} versus{" "}
          {formatRatio(armBu.pass, armBu.n)}. Exact repeats — {data.repeatScope} — drop to a{" "}
          {formatSecondsFixed(armD.medianS, 1)} median and {formatUsd(armD.usdPerTask, 4)} mean API
          cost.
        </p>
      </div>

      <ChartFrame
        className="mt-6"
        variant="solid"
        title={`Atlas vs browser-use (${armBu.n} tasks · ${data.dev3Sites} sites)`}
        badge={data.model}
        headerRight={mobileToggle}
        srTable={srTable}
        caption={
          <div className="space-y-1">
            <p>
              Tuned benchmark ({data.date}) with pre-built site maps; reworded (n={data.arms[2].n})
              and new-value (n={data.arms[3].n}) rows run on the eligible subsets. Excluding two
              site-down tasks (n={d38Bu.n}): browser-use {formatRatio(d38Bu.pass, d38Bu.n)}, Atlas
              first write {formatRatio(d38First.pass, d38First.n)}, Atlas repeat{" "}
              {formatRatio(d38Rep.pass, d38Rep.n)}. Exact repeats included {armD.wrong} false accept.
            </p>
            <p>
              Exact-repeat mean: {formatSecondsFixed(armD.meanS, 1)}, p90:{" "}
              {formatSecondsFixed(armD.p90S, 1)}. Browser-use mean: {formatSecondsFixed(armBu.meanS, 1)},
              p90: {formatSecondsFixed(armBu.p90S, 1)}.
            </p>
          </div>
        }
      >
        {/* Legend */}
        <div className="mb-4 flex flex-wrap items-center gap-x-5 gap-y-2 border-b border-stage-border pb-3.5 font-data text-xs text-faint">
          <span className="inline-flex items-center gap-2">
            <span className="inline-block h-2.5 w-3.5 rounded-full bg-baseline" aria-hidden="true" />
            browser-use
          </span>
          <span className="inline-flex items-center gap-2">
            <span
              className="inline-block h-2.5 w-3.5 rounded-full"
              style={{ backgroundColor: "#5C5046" }}
              aria-hidden="true"
            />
            Atlas, first write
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
        </div>

        {/* Desktop paired SVG */}
        <div className="hidden md:block">
          <svg
            viewBox="0 0 980 356"
            width="100%"
            role="img"
            aria-labelledby="h2h-desktop-title h2h-desktop-desc"
            className="block w-full"
          >
            <title id="h2h-desktop-title">
              Atlas vs browser-use: median wall time and cost per task
            </title>
            <desc id="h2h-desktop-desc">
              Paired horizontal bar chart comparing browser-use and Atlas across first write,
              reworded question, new value, and exact repeat. Atlas exact repeat is{" "}
              {data.repeatVsBrowserUseSpeedup} faster and {data.repeatVsBrowserUseCostRatio}{" "}
              cheaper than browser-use.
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
              y2={336}
              stroke="#2A231D"
              strokeWidth="1"
            />

            {TIME_TICKS.map((tick) => {
              const tx = DESK_TIME_X0 + (tick / TIME_DOMAIN_MAX) * DESK_TIME_W;
              return (
                <g key={`t-tick-${tick}`}>
                  <line x1={tx} y1={36} x2={tx} y2={328} stroke="#2A231D" strokeWidth="1" />
                  <text
                    x={tx}
                    y={346}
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
                  <line x1={cx} y1={36} x2={cx} y2={328} stroke="#2A231D" strokeWidth="1" />
                  <text
                    x={cx}
                    y={346}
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
              const isRepeat = arm.encoding === "repeat";

              return (
                <g key={arm.id}>
                  <text
                    x={DESK_LABEL_X}
                    y={y + 11}
                    fill={isRepeat ? "#E87A48" : "#F4EFE8"}
                    fontSize="12.5"
                    fontWeight={isRepeat ? "600" : "500"}
                    fontFamily="var(--font-dm-sans), sans-serif"
                  >
                    {arm.shortLabel}
                  </text>
                  <text
                    x={DESK_LABEL_X}
                    y={y + 26}
                    fill="#8A8177"
                    fontSize="10"
                    fontFamily="var(--font-plex), monospace"
                  >
                    {arm.phaseNote}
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
                    {formatSecondsFixed(arm.medianS, 1)} · {formatRatio(arm.pass, arm.n)}
                  </text>
                  <text
                    x={DESK_TIME_X0 + tW + 10}
                    y={y + 24}
                    fill="#8A8177"
                    fontSize="10"
                    fontFamily="var(--font-plex), monospace"
                  >
                    {arm.zeroCallRows !== undefined
                      ? `${arm.zeroCallRows}/${arm.n} zero-call`
                      : arm.callsPerTask !== undefined
                        ? formatCalls(arm.callsPerTask)
                        : "every visit"}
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

        {/* Mobile HTML bars */}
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
                <div
                  key={`m-${arm.id}`}
                  className="rounded-xl border border-stage-border bg-bg p-3"
                >
                  <div className="flex items-baseline justify-between gap-2">
                    <span
                      className={`text-[13px] font-medium ${
                        isRepeat ? "text-copper" : "text-warm-ink"
                      }`}
                    >
                      {arm.shortLabel}
                    </span>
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
                    <span>{arm.phaseNote}</span>
                  </div>
                </div>
              );
            })}
          </div>
        </div>
      </ChartFrame>

      <div className="mt-4 grid gap-3 sm:grid-cols-2" role="group" aria-label="API-cost break-even">
        {[data.breakEven.model_built_maps, data.breakEven.zero_cost_automaps].map((scenario) => {
          const isHistorical = scenario.id === data.breakEven.model_built_maps.id;
          const allRecorded = data.breakEven.all_recorded_map_attempts;
          const allAttemptsDisclosure = `Counting all recorded rebuild attempts in dev3_maps.jsonl (${formatUsd(allRecorded.map_cost_total_usd, 4)}): ${allRecorded.visits_per_task} visits per task.`;
          return (
            <div
              key={scenario.id}
              data-break-even-scenario={scenario.id}
              className="d8-stage px-4 py-4"
            >
              <p className="text-xs font-medium text-stone">API-cost break-even · {scenario.label}</p>
              <p data-break-even-kpi className="d8-kpi-val mt-3 text-warm-ink">
                {scenario.visits_per_task} visits per task
              </p>
              <p className="mt-1 text-xs leading-relaxed text-faint">
                {isHistorical ? (
                  <>
                    Latest completed map spend: {formatUsd(scenario.map_cost_total_usd, 4)}.{" "}
                    <span data-break-even-all-attempts>{allAttemptsDisclosure}</span>{" "}
                  </>
                ) : (
                  <>Projection assuming unchanged solve costs. </>
                )}
                Suite average; the first write is visit 1.
              </p>
            </div>
          );
        })}
      </div>
      <p className="mt-3 max-w-[82ch] text-xs leading-relaxed text-faint">
        {data.breakEven.formula}. The one-build-per-site historical estimate uses the latest completed
        model-built map per site: {formatUsd(data.breakEven.model_built_map_cost_total_usd, 4)} across{" "}
        {data.breakEven.site_count} sites, allocated over {data.breakEven.task_count} benchmark tasks
        as {formatUsd(data.breakEven.model_built_map_cost_per_task_usd, 4)} per task. Counting all{" "}
        {data.breakEven.all_recorded_map_attempts.recorded_attempts} recorded map attempts in dev3_maps.jsonl gives{" "}
        {formatUsd(data.breakEven.all_recorded_map_attempts.map_cost_total_usd, 4)} and{" "}
        {data.breakEven.all_recorded_map_attempts.visits_per_task} visits per task. The zero-cost
        automap figure is a projection assuming unchanged solve costs; it means zero model/API cost
        for mapping, not zero machine time. This is a suite-average API-cost calculation, not a latency
        or accuracy claim.
      </p>
    </RailSection>
  );
}
