import type { GrokBotComparisonData } from "@/lib/stats";
import {
  cleanDateLabel,
  formatCalls,
  formatExactUsd,
  formatRatio,
  formatRatioX,
  formatRawSeconds,
} from "@/lib/format";
import { RailSection } from "./Rail";
import { ChartFrame } from "./ChartFrame";
import { ArmLabel, ArmText, SvgArmLabel } from "./ArmLabel";

interface GrokBotComparisonProps {
  comparison: GrokBotComparisonData;
}

// Pure layout scale definitions (log-scale axis from half a second to 100 s)
const LOG_MIN_S = 1 / 2;
const LOG_MAX_S = 100;
const LOG_TICKS = [1 / 2, 1, 2, 5, 10, 20, 50, 100] as const;
const MOBILE_TICKS = [1, 10, 100] as const;

const PLOT_X0 = 248;
const PLOT_W = 584;
const CALLOUT_X = 972;
const ROW_Y0 = 44;
const ROW_STEP = 84;
const AXIS_Y = 382;

function logFraction(seconds: number): number {
  const lo = Math.log10(LOG_MIN_S);
  const hi = Math.log10(LOG_MAX_S);
  const clamped = Math.max(LOG_MIN_S, Math.min(LOG_MAX_S, seconds));
  return (Math.log10(clamped) - lo) / (hi - lo);
}

function wrapTwoLines(text: string, maxChars: number): [string, string | null] {
  if (text.length <= maxChars) return [text, null];
  const words = text.split(/\s+/);
  let line1 = "";
  let idx = 0;
  while (idx < words.length) {
    const candidate = line1 ? `${line1} ${words[idx]}` : words[idx];
    if (candidate.length > maxChars && line1) break;
    line1 = candidate;
    idx++;
  }
  const rest = words.slice(idx).join(" ");
  return [line1, rest || null];
}

export function GrokBotComparison({ comparison }: GrokBotComparisonProps) {
  const { arms, armSetup, phases, rows, followUp, totals, ratios, windows } = comparison;
  const warm = totals.warmRepeat;
  const first = totals.firstVisit;
  const allRuns = totals.allRuns;

  const warmAtlasCalls = warm.atlas.modelCalls ?? 0;
  const warmAtlasUsd = warm.atlas.totalUsd ?? 0;
  const firstAtlasCalls = first.atlas.modelCalls ?? 0;
  const firstAtlasUsd = first.atlas.totalUsd ?? 0;

  const srTable = (
    <table>
      <caption>
        <ArmLabel label={arms.baseline.label} /> vs <ArmLabel label={arms.atlas.label} />: warm
        repeat and first visit wall times by site
      </caption>
      <thead>
        <tr>
          <th scope="col">Site</th>
          <th scope="col">
            <ArmLabel label={arms.baseline.short} /> warm repeat
          </th>
          <th scope="col">
            <ArmLabel label={arms.atlas.short} /> warm repeat
          </th>
          <th scope="col">Warm speedup</th>
          <th scope="col">
            <ArmLabel label={arms.baseline.short} /> first visit
          </th>
          <th scope="col">
            <ArmLabel label={arms.atlas.short} /> first visit
          </th>
        </tr>
      </thead>
      <tbody>
        {rows.map((row) => (
          <tr key={row.id}>
            <td>{row.site}</td>
            <td>{formatRawSeconds(row.warmRepeat.baseline.wallS)}</td>
            <td>{formatRawSeconds(row.warmRepeat.atlas.wallS)}</td>
            <td>{formatRatioX(row.warmRepeat.speedup)}</td>
            <td>{formatRawSeconds(row.firstVisit.baseline.wallS)}</td>
            <td>{formatRawSeconds(row.firstVisit.atlas.wallS)}</td>
          </tr>
        ))}
      </tbody>
    </table>
  );

  return (
    <RailSection id="comparison">
      {/* Headline & 1-sentence takeaway leading with warm repeats */}
      <div className="max-w-[74ch]">
        <h2 className="d8-section-h2">
          <ArmLabel label={arms.baseline.label} /> vs. <ArmLabel label={arms.atlas.label} />:{" "}
          <span className="text-copper">{formatRatioX(ratios.warmSpeedupTotal)} faster</span> on warm
          repeats.
        </h2>
        <p className="mt-3 text-base text-stone">
          Asking the same thing again across {comparison.sites} live public sites,{" "}
          <ArmLabel label={arms.atlas.label} className="text-warm-ink" /> took{" "}
          <span className="font-data text-warm-ink">{formatRawSeconds(warm.atlas.totalWallS)}</span>{" "}
          in total vs{" "}
          <span className="font-data text-warm-ink">
            {formatRawSeconds(warm.baseline.totalWallS)}
          </span>{" "}
          for <ArmLabel label={arms.baseline.label} /> alone (
          <span className="font-data font-medium text-copper">
            {formatRatioX(ratios.warmSpeedupTotal)} faster
          </span>
          ; medians{" "}
          <span className="font-data text-warm-ink">
            {formatRawSeconds(warm.atlas.medianWallS)}
          </span>{" "}
          vs{" "}
          <span className="font-data text-warm-ink">
            {formatRawSeconds(warm.baseline.medianWallS)}
          </span>
          ,{" "}
          <span className="font-data text-copper">{formatRatioX(ratios.warmSpeedupMedian)}</span>),
          with{" "}
          <span className="font-data text-warm-ink">{warmAtlasCalls} model calls</span> and{" "}
          <span className="font-data text-warm-ink">{formatExactUsd(warmAtlasUsd)}</span> — both{" "}
          <span className="font-data text-sage">
            {formatRatio(warm.atlas.verified, comparison.sites)}
          </span>{" "}
          correct, <span className="font-data text-sage">{warm.atlas.wrong} wrong</span>.
        </p>
      </div>

      {/* Hero chart: per-site warm repeat paired horizontal bars on a log scale */}
      <ChartFrame
        className="mt-6"
        variant="solid"
        title="Warm repeats by site"
        badge={`log scale · ${warmAtlasCalls} model calls · ${formatExactUsd(warmAtlasUsd)}`}
        badgeTone="copper"
        srTable={srTable}
      >
        {/* Legend */}
        <div className="mb-5 flex flex-wrap items-center justify-between gap-x-6 gap-y-2 border-b border-stage-border pb-3.5 font-data text-xs text-faint">
          <div className="flex flex-wrap items-center gap-x-6 gap-y-2">
            <span className="inline-flex items-center gap-2">
              <span
                className="inline-block h-2.5 w-4 rounded-full bg-baseline"
                aria-hidden="true"
              />
              <ArmLabel label={arms.baseline.label} />
            </span>
            <span className="inline-flex items-center gap-2">
              <span
                className="inline-block h-2.5 w-4 rounded-full bg-gradient-to-r from-copper to-copper-soft shadow-[0_0_12px_rgba(232,122,72,0.55)]"
                aria-hidden="true"
              />
              <ArmLabel label={arms.atlas.label} className="text-warm-ink" />
            </span>
          </div>
          <span className="text-[11px] text-stone">Log scale (seconds) · shorter is faster</span>
        </div>

        {/* Desktop SVG paired log-scale chart */}
        <div className="hidden md:block">
          <svg
            viewBox="0 0 980 426"
            width="100%"
            role="img"
            aria-label={`${arms.baseline.label} vs ${arms.atlas.label}: warm repeat wall time by site on a log scale`}
            className="block w-full"
          >
            <title id="gb-warm-title">{`Warm repeat wall time by site (log scale)`}</title>
            <desc id="gb-warm-desc">
              {`Paired horizontal bar chart on a log scale from ${formatRawSeconds(LOG_MIN_S)} to ${formatRawSeconds(LOG_MAX_S)} across ${comparison.sites} live sites. Total warm repeat time drops from ${formatRawSeconds(warm.baseline.totalWallS)} to ${formatRawSeconds(warm.atlas.totalWallS)} (${formatRatioX(ratios.warmSpeedupTotal)} faster).`}
            </desc>
            <defs>
              <linearGradient id="atlas-hot-copper" x1="0%" y1="0%" x2="100%" y2="0%">
                <stop offset="0%" stopColor="#E87A48" />
                <stop offset="100%" stopColor="#F4B08E" />
              </linearGradient>
              <filter id="atlas-copper-glow" x="-8%" y="-60%" width="124%" height="220%">
                <feDropShadow
                  dx="0"
                  dy="0"
                  stdDeviation="4"
                  floodColor="rgba(232, 122, 72, 0.55)"
                />
              </filter>
            </defs>

            {/* Column headers */}
            <text
              x={8}
              y={22}
              fill="#8A8177"
              fontSize="11"
              fontFamily="var(--font-plex), monospace"
            >
              Site &amp; task
            </text>
            <text
              x={PLOT_X0}
              y={22}
              fill="#F4EFE8"
              fontSize="11.5"
              fontWeight="500"
              fontFamily="var(--font-plex), monospace"
            >
              Warm repeat time (log scale)
            </text>
            <text
              x={CALLOUT_X}
              y={22}
              textAnchor="end"
              fill="#F4B08E"
              fontSize="11.5"
              fontWeight="500"
              fontFamily="var(--font-plex), monospace"
            >
              Speedup
            </text>

            {/* Vertical log-scale gridlines and bottom ticks */}
            {LOG_TICKS.map((tick) => {
              const tx = PLOT_X0 + logFraction(tick) * PLOT_W;
              return (
                <g key={`log-tick-${tick}`}>
                  <line
                    x1={tx}
                    y1={36}
                    x2={tx}
                    y2={AXIS_Y}
                    stroke="#2A231D"
                    strokeWidth="1"
                    strokeDasharray="2 4"
                  />
                  <line x1={tx} y1={AXIS_Y} x2={tx} y2={AXIS_Y + 5} stroke="#4A4038" strokeWidth="1" />
                  <text
                    x={tx}
                    y={AXIS_Y + 20}
                    textAnchor="middle"
                    fill="#8A8177"
                    fontSize="10.5"
                    fontFamily="var(--font-plex), monospace"
                  >
                    {formatRawSeconds(tick)}
                  </text>
                </g>
              );
            })}

            <line
              x1={PLOT_X0}
              y1={AXIS_Y}
              x2={PLOT_X0 + PLOT_W}
              y2={AXIS_Y}
              stroke="#4A4038"
              strokeWidth="1"
            />
            <text
              x={PLOT_X0 + PLOT_W / 2}
              y={420}
              textAnchor="middle"
              fill="#A89F95"
              fontSize="10.5"
              fontFamily="var(--font-plex), monospace"
            >
              Wall time in seconds (log scale)
            </text>

            {/* Per-site paired bars */}
            {rows.map((row, idx) => {
              const ry = ROW_Y0 + idx * ROW_STEP;
              const baseW = Math.max(10, logFraction(row.warmRepeat.baseline.wallS) * PLOT_W);
              const atlasW = Math.max(10, logFraction(row.warmRepeat.atlas.wallS) * PLOT_W);
              const atlasFitsInside = atlasW >= 170;
              const [taskLine1, taskLine2] = wrapTwoLines(row.task, 32);

              return (
                <g key={row.id}>
                  {idx > 0 ? (
                    <line
                      x1={8}
                      y1={ry - 10}
                      x2={CALLOUT_X}
                      y2={ry - 10}
                      stroke="#2A231D"
                      strokeWidth="1"
                    />
                  ) : null}

                  {/* Site & task label */}
                  <text
                    x={8}
                    y={ry + 21}
                    fill="#F4EFE8"
                    fontSize="14"
                    fontWeight="600"
                    fontFamily="var(--font-dm-sans), sans-serif"
                  >
                    {row.site}
                  </text>
                  <text
                    x={8}
                    y={ry + 39}
                    fill="#8A8177"
                    fontSize="11"
                    fontFamily="var(--font-dm-sans), sans-serif"
                  >
                    {taskLine1}
                  </text>
                  {taskLine2 ? (
                    <text
                      x={8}
                      y={ry + 54}
                      fill="#8A8177"
                      fontSize="11"
                      fontFamily="var(--font-dm-sans), sans-serif"
                    >
                      {taskLine2}
                    </text>
                  ) : null}

                  {/* Track backgrounds */}
                  <rect
                    x={PLOT_X0}
                    y={ry + 6}
                    width={PLOT_W}
                    height={24}
                    rx={6}
                    fill="rgba(16, 13, 11, 0.85)"
                  />
                  <rect
                    x={PLOT_X0}
                    y={ry + 36}
                    width={PLOT_W}
                    height={26}
                    rx={6}
                    fill="rgba(16, 13, 11, 0.85)"
                  />

                  {/* Baseline bar (muted stone) */}
                  <rect
                    x={PLOT_X0}
                    y={ry + 6}
                    width={baseW}
                    height={24}
                    rx={6}
                    fill="#4A4038"
                    stroke="#5C5046"
                    strokeWidth="1"
                  />
                  <text
                    x={PLOT_X0 + 10}
                    y={ry + 22}
                    fontSize="10.5"
                    fontFamily="var(--font-plex), monospace"
                  >
                    <SvgArmLabel label={arms.baseline.short} fill="#A89F95" />
                  </text>
                  <text
                    x={PLOT_X0 + baseW - 10}
                    y={ry + 22}
                    textAnchor="end"
                    fill="#F4EFE8"
                    fontSize="12"
                    fontWeight="500"
                    fontFamily="var(--font-plex), monospace"
                  >
                    {formatRawSeconds(row.warmRepeat.baseline.wallS)}
                  </text>

                  {/* Atlas bar (hot copper gradient + glow) */}
                  <rect
                    x={PLOT_X0}
                    y={ry + 36}
                    width={atlasW}
                    height={26}
                    rx={6}
                    fill="url(#atlas-hot-copper)"
                    filter="url(#atlas-copper-glow)"
                  />
                  {atlasFitsInside ? (
                    <>
                      <text
                        x={PLOT_X0 + 10}
                        y={ry + 53}
                        fontSize="10.5"
                        fontWeight="600"
                        fontFamily="var(--font-plex), monospace"
                      >
                        <SvgArmLabel label={arms.atlas.short} fill="#100D0B" />
                      </text>
                      <text
                        x={PLOT_X0 + atlasW - 10}
                        y={ry + 53}
                        textAnchor="end"
                        fill="#100D0B"
                        fontSize="12.5"
                        fontWeight="700"
                        fontFamily="var(--font-plex), monospace"
                      >
                        {formatRawSeconds(row.warmRepeat.atlas.wallS)}
                      </text>
                    </>
                  ) : (
                    <text
                      x={PLOT_X0 + atlasW + 10}
                      y={ry + 53}
                      fontSize="12.5"
                      fontFamily="var(--font-plex), monospace"
                    >
                      <tspan fill="#F4B08E" fontWeight="700">
                        {formatRawSeconds(row.warmRepeat.atlas.wallS)}
                      </tspan>
                      <tspan fill="#8A8177" fontSize="10.5">
                        {" · "}
                      </tspan>
                      <SvgArmLabel label={arms.atlas.short} fill="#A89F95" fontSize="10.5" />
                    </text>
                  )}

                  {/* Bold copper speedup callout */}
                  <text
                    x={CALLOUT_X}
                    y={ry + 38}
                    textAnchor="end"
                    fill="#E87A48"
                    fontSize="24"
                    fontWeight="700"
                    fontFamily="var(--font-plex), monospace"
                  >
                    {formatRatioX(row.warmRepeat.speedup)}
                  </text>
                  <text
                    x={CALLOUT_X}
                    y={ry + 54}
                    textAnchor="end"
                    fill="#F4B08E"
                    fontSize="10.5"
                    fontFamily="var(--font-plex), monospace"
                  >
                    faster
                  </text>
                </g>
              );
            })}
          </svg>
        </div>

        {/* Mobile HTML paired bars (390px-safe, no tiny SVG text, zero horizontal overflow) */}
        <div className="space-y-5 md:hidden">
          {rows.map((row) => {
            const basePct = Math.round(logFraction(row.warmRepeat.baseline.wallS) * 100);
            const atlasPct = Math.max(8, Math.round(logFraction(row.warmRepeat.atlas.wallS) * 100));
            const atlasInside = atlasPct >= 44;

            return (
              <div
                key={`m-${row.id}`}
                className="border-t border-stage-border pt-4 first:border-t-0 first:pt-0"
              >
                <div className="flex items-start justify-between gap-3">
                  <div className="min-w-0">
                    <h3 className="text-sm font-semibold text-warm-ink">{row.site}</h3>
                    <p className="mt-0.5 text-xs leading-snug text-faint">{row.task}</p>
                  </div>
                  <div className="shrink-0 text-right">
                    <div className="font-data text-lg font-bold leading-none text-copper">
                      {formatRatioX(row.warmRepeat.speedup)}
                    </div>
                    <div className="font-data mt-0.5 text-[10px] text-copper-soft">faster</div>
                  </div>
                </div>

                <div className="mt-3 space-y-2">
                  {/* Baseline bar */}
                  <div className="relative flex h-7 w-full items-center overflow-hidden rounded-md bg-bg/85">
                    <div
                      className="flex h-full items-center justify-between gap-2 rounded-md border border-[#5C5046] bg-baseline px-2.5"
                      style={{ width: `${basePct}%` }}
                    >
                      <ArmLabel
                        label={arms.baseline.short}
                        className="font-data truncate text-[10px] text-stone"
                      />
                      <span className="font-data shrink-0 text-xs font-medium text-warm-ink">
                        {formatRawSeconds(row.warmRepeat.baseline.wallS)}
                      </span>
                    </div>
                  </div>

                  {/* Atlas hot copper bar */}
                  <div className="relative flex h-7 w-full items-center overflow-hidden rounded-md bg-bg/85">
                    <div
                      className="flex h-full shrink-0 items-center justify-between gap-2 rounded-md bg-gradient-to-r from-copper to-copper-soft px-2.5 shadow-[0_0_16px_rgba(232,122,72,0.45)]"
                      style={{ width: `${atlasPct}%` }}
                    >
                      {atlasInside ? (
                        <>
                          <ArmLabel
                            label={arms.atlas.short}
                            className="font-data truncate text-[10px] font-semibold text-bg"
                          />
                          <span className="font-data shrink-0 text-xs font-bold text-bg">
                            {formatRawSeconds(row.warmRepeat.atlas.wallS)}
                          </span>
                        </>
                      ) : null}
                    </div>
                    {!atlasInside ? (
                      <div className="font-data ml-2 flex min-w-0 items-baseline gap-1.5 text-xs">
                        <span className="shrink-0 font-bold text-copper-soft">
                          {formatRawSeconds(row.warmRepeat.atlas.wallS)}
                        </span>
                        <ArmLabel label={arms.atlas.short} className="truncate text-[10px] text-stone" />
                      </div>
                    ) : null}
                  </div>
                </div>
              </div>
            );
          })}

          {/* Mobile log-scale axis ruler */}
          <div className="border-t border-stage-border pt-3">
            <div className="relative h-5 w-full font-data text-[10px] text-faint">
              {MOBILE_TICKS.map((tick, idx) => {
                const leftPct = Math.round(logFraction(tick) * 100);
                const alignClass =
                  idx === 0
                    ? "left-0"
                    : idx === MOBILE_TICKS.length - 1
                      ? "right-0"
                      : "-translate-x-1/2";
                return (
                  <span
                    key={`m-tick-${tick}`}
                    className={`absolute top-0 ${alignClass}`}
                    style={
                      idx === 0 || idx === MOBILE_TICKS.length - 1
                        ? undefined
                        : { left: `${leftPct}%` }
                    }
                  >
                    {formatRawSeconds(tick)}
                  </span>
                );
              })}
            </div>
            <p className="font-data mt-1 text-center text-[10px] text-stone">
              Log scale (seconds) · shorter is faster
            </p>
          </div>
        </div>

        {/* Warm-repeat summary footer strip inside the hero frame */}
        <div className="mt-6 grid grid-cols-1 gap-3 border-t border-stage-border pt-4 sm:grid-cols-3">
          <div className="rounded-xl border border-copper/35 bg-surface px-3.5 py-2.5">
            <div className="text-[11px] text-copper-soft">Warm repeats total ({comparison.sites} sites)</div>
            <div className="font-data mt-1 flex flex-wrap items-baseline gap-x-2 text-xs">
              <span className="font-semibold text-copper">
                {formatRawSeconds(warm.atlas.totalWallS)}
              </span>
              <span className="text-faint">vs</span>
              <span className="text-warm-ink">{formatRawSeconds(warm.baseline.totalWallS)}</span>
              <span className="font-semibold text-copper-soft">
                ({formatRatioX(ratios.warmSpeedupTotal)})
              </span>
            </div>
          </div>

          <div className="rounded-xl border border-stage-border bg-surface px-3.5 py-2.5">
            <div className="text-[11px] text-faint">Warm repeats median</div>
            <div className="font-data mt-1 flex flex-wrap items-baseline gap-x-2 text-xs">
              <span className="font-semibold text-copper">
                {formatRawSeconds(warm.atlas.medianWallS)}
              </span>
              <span className="text-faint">vs</span>
              <span className="text-warm-ink">{formatRawSeconds(warm.baseline.medianWallS)}</span>
              <span className="text-copper-soft">({formatRatioX(ratios.warmSpeedupMedian)})</span>
            </div>
          </div>

          <div className="rounded-xl border border-sage/30 bg-surface px-3.5 py-2.5">
            <div className="text-[11px] text-sage">Verification &amp; warm repeat cost</div>
            <div className="font-data mt-1 text-xs text-warm-ink">
              {formatRatio(warm.atlas.verified, comparison.sites)} both arms · {warm.atlas.wrong}{" "}
              wrong · {warmAtlasCalls} calls · {formatExactUsd(warmAtlasUsd)}
            </div>
          </div>
        </div>
      </ChartFrame>

      {/* Compact secondary view: two columns on desktop, stacked on mobile */}
      <div className="mt-5 grid grid-cols-1 gap-4 lg:grid-cols-2">
        {/* (a) First visits per site + totals + plain trade-off */}
        <div className="rounded-2xl border border-stage-border bg-surface p-4 sm:p-5">
          <div className="flex flex-wrap items-baseline justify-between gap-2">
            <h3 className="text-sm font-semibold text-warm-ink">
              First visits (upfront trade-off)
            </h3>
            <span className="font-data rounded-full border border-stage-border bg-bg px-2.5 py-0.5 text-[11px] text-stone">
              <ArmLabel label={arms.baseline.short} /> {formatRatioX(ratios.firstVisitAtlasSlowerTotal)}{" "}
              faster
            </span>
          </div>

          <p className="mt-2 text-xs leading-relaxed text-stone">
            On first visits, <ArmLabel label={arms.baseline.label} className="text-warm-ink" /> was
            faster (
            <span className="font-data text-warm-ink">
              {formatRawSeconds(first.baseline.totalWallS)}
            </span>{" "}
            vs{" "}
            <span className="font-data text-warm-ink">
              {formatRawSeconds(first.atlas.totalWallS)}
            </span>{" "}
            total,{" "}
            <span className="font-data text-warm-ink">
              {formatRatioX(ratios.firstVisitAtlasSlowerTotal)}
            </span>
            ; medians{" "}
            <span className="font-data text-warm-ink">
              {formatRawSeconds(first.baseline.medianWallS)}
            </span>{" "}
            vs{" "}
            <span className="font-data text-warm-ink">
              {formatRawSeconds(first.atlas.medianWallS)}
            </span>
            ,{" "}
            <span className="font-data text-warm-ink">
              {formatRatioX(ratios.firstVisitAtlasSlowerMedian)}
            </span>
            ) because Atlas maps the site and writes and verifies a script first.
          </p>

          <table className="mt-3.5 w-full border-collapse text-left font-data text-xs">
            <thead>
              <tr className="border-b border-stage-border text-[11px] text-faint">
                <th scope="col" className="py-1.5 pr-2 font-normal">
                  Site
                </th>
                <th scope="col" className="py-1.5 pr-2 text-right font-normal">
                  <ArmLabel label={arms.baseline.short} />
                </th>
                <th scope="col" className="py-1.5 pr-2 text-right font-normal">
                  <ArmLabel label={arms.atlas.short} />
                </th>
                <th scope="col" className="py-1.5 text-right font-normal">
                  Slower
                </th>
              </tr>
            </thead>
            <tbody className="divide-y divide-stage-border">
              {rows.map((row) => (
                <tr key={`fv-${row.id}`}>
                  <td className="py-2 pr-2 font-sans text-xs text-warm-ink">{row.site}</td>
                  <td className="py-2 pr-2 text-right text-warm-ink">
                    {formatRawSeconds(row.firstVisit.baseline.wallS)}
                  </td>
                  <td className="py-2 pr-2 text-right text-stone">
                    {formatRawSeconds(row.firstVisit.atlas.wallS)}
                  </td>
                  <td className="py-2 text-right text-faint">
                    {formatRatioX(row.firstVisit.atlasSlowerBy)}
                  </td>
                </tr>
              ))}
              <tr className="border-t border-stage-border font-medium">
                <td className="pt-2.5 pr-2 font-sans text-xs text-warm-ink">Total ({comparison.sites} sites)</td>
                <td className="pt-2.5 pr-2 text-right text-warm-ink">
                  {formatRawSeconds(first.baseline.totalWallS)}
                </td>
                <td className="pt-2.5 pr-2 text-right text-stone">
                  {formatRawSeconds(first.atlas.totalWallS)}
                </td>
                <td className="pt-2.5 text-right text-stone">
                  {formatRatioX(ratios.firstVisitAtlasSlowerTotal)}
                </td>
              </tr>
            </tbody>
          </table>
        </div>

        {/* Right column: (b) Turing follow-up + (c) Pricing */}
        <div className="flex flex-col gap-4">
          {/* (b) Follow-up */}
          <div className="rounded-2xl border border-stage-border bg-surface p-4 sm:p-5">
            <div className="flex flex-wrap items-baseline justify-between gap-2">
              <h3 className="text-sm font-semibold text-warm-ink">
                Follow-up: {followUp.site}
              </h3>
              <span className="font-data rounded-full border border-copper/40 bg-bg px-2.5 py-0.5 text-[11px] font-medium text-copper-soft">
                {formatRatioX(followUp.speedup)} faster
              </span>
            </div>
            <p className="mt-1 text-xs text-faint">{followUp.task}</p>

            <div className="font-data mt-3 flex flex-wrap items-baseline gap-x-4 gap-y-1 text-xs">
              <span>
                <ArmLabel label={arms.baseline.short} className="text-stone" />{" "}
                <span className="text-warm-ink">{formatRawSeconds(followUp.baseline.wallS)}</span>
              </span>
              <span className="text-faint">vs</span>
              <span>
                <ArmLabel label={arms.atlas.short} className="text-copper-soft" />{" "}
                <span className="font-semibold text-copper">
                  {formatRawSeconds(followUp.atlas.wallS)}
                </span>
              </span>
            </div>
            <p className="font-data mt-1.5 text-[11px] text-faint">
              Atlas: {formatCalls(followUp.atlas.modelCalls)} · {formatExactUsd(followUp.atlas.usd)}{" "}
              · {followUp.atlas.how} (answer: {followUp.answer})
            </p>
          </div>

          {/* (c) Pricing */}
          <div className="flex-1 rounded-2xl border border-stage-border bg-surface p-4 sm:p-5">
            <h3 className="text-sm font-semibold text-warm-ink">Pricing</h3>
            <dl className="font-data mt-2.5 space-y-1.5 text-xs">
              <div className="flex flex-wrap items-baseline justify-between gap-2">
                <dt className="text-stone">
                  Atlas first visits ({formatCalls(firstAtlasCalls)})
                </dt>
                <dd className="m-0 text-warm-ink">{formatExactUsd(firstAtlasUsd)}</dd>
              </div>
              <div className="flex flex-wrap items-baseline justify-between gap-2">
                <dt className="text-stone">
                  Atlas warm repeats ({formatCalls(warmAtlasCalls)})
                </dt>
                <dd className="m-0 font-semibold text-copper">{formatExactUsd(warmAtlasUsd)}</dd>
              </div>
              <div className="flex flex-wrap items-baseline justify-between gap-2">
                <dt className="text-stone">
                  Atlas follow-up ({formatCalls(followUp.atlas.modelCalls)})
                </dt>
                <dd className="m-0 text-warm-ink">{formatExactUsd(followUp.atlas.usd)}</dd>
              </div>
              <div className="flex flex-wrap items-baseline justify-between gap-2 border-t border-stage-border pt-1.5">
                <dt className="text-stone">
                  <ArmLabel label={arms.baseline.label} /> cost
                </dt>
                <dd className="m-0 text-faint">not reported</dd>
              </div>
            </dl>
            <p className="mt-3 border-t border-stage-border pt-2.5 text-[11px] leading-relaxed text-faint">
              <ArmText text={comparison.pricingNote} arms={arms} />
            </p>
          </div>
        </div>
      </div>

      {/* One line from totals.all_runs */}
      <p className="mt-4 rounded-xl border border-stage-border bg-surface-2 px-4 py-3 text-xs leading-relaxed text-stone">
        <span className="font-semibold text-warm-ink">
          Across all {allRuns.atlas.runs} runs per arm:
        </span>{" "}
        <ArmLabel label={arms.baseline.label} className="text-warm-ink" /> alone was still quicker
        overall (
        <span className="font-data text-warm-ink">
          {formatRawSeconds(allRuns.baseline.totalWallS)}
        </span>{" "}
        vs{" "}
        <span className="font-data text-warm-ink">
          {formatRawSeconds(allRuns.atlas.totalWallS)}
        </span>
        ); Atlas pulls ahead the more a task repeats.
      </p>

      {/* One short "How this was measured" footnote */}
      <div className="mt-4 rounded-2xl border border-stage-border bg-surface px-5 py-4 text-xs leading-relaxed text-faint">
        <p className="font-semibold text-stone">
          How this was measured · {cleanDateLabel(comparison.date)}
        </p>
        <dl className="mt-2.5 space-y-1.5">
          <div>
            <dt className="inline font-medium text-stone">Setups: </dt>
            <dd className="inline">
              <ArmText text={armSetup.baseline} arms={arms} armClassName="text-stone" />{" "}
              <ArmLabel label={arms.atlas.label} className="text-stone" /> —{" "}
              <ArmText text={armSetup.atlas} arms={arms} />
            </dd>
          </div>
          <div>
            <dt className="inline font-medium text-stone">Phases: </dt>
            <dd className="inline">
              Warm repeat — {phases.warmRepeat} First visit — {phases.firstVisit} Follow-up —{" "}
              {phases.followUp}
            </dd>
          </div>
          <div>
            <dt className="inline font-medium text-stone">Time windows: </dt>
            <dd className="font-data inline text-[11px]">
              <ArmLabel label={arms.atlas.short} />: {windows.atlas};{" "}
              <ArmLabel label={arms.baseline.short} />: {windows.baseline}.
            </dd>
          </div>
          <div>
            <dt className="inline font-medium text-stone">Code: </dt>
            <dd className="font-data inline text-[11px]">{comparison.code}</dd>
          </div>
        </dl>
        <ul className="mt-2.5 list-disc space-y-1 border-t border-stage-border pt-2.5 pl-4">
          {comparison.caveats.map((caveat) => (
            <li key={caveat}>
              <ArmText text={caveat} arms={arms} />
            </li>
          ))}
        </ul>
      </div>
    </RailSection>
  );
}
