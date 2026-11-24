"use client";

import { useState } from "react";
import type { AtlasStats, Heldout6Data } from "@/lib/stats";
import { formatRatio, formatSecondsFixed, formatUsd } from "@/lib/format";
import { RailSection } from "../Rail";
import { ChartFrame } from "../ChartFrame";

interface MapAndReplayProps {
  mapping: AtlasStats["mapping"];
  replay: AtlasStats["replayBench"];
  heldout6: Heldout6Data;
  nightlyScripts: number;
}

// Pure layout geometry constants
const MAP_MAX_S = 200;
const MAP_TICKS = [0, 50, 100, 150, 200];
const MAP_LABEL_X = 4;
const MAP_BAR_X0 = 164;
const MAP_BAR_W = 468;
const MAP_ROW_Y0 = 30;
const MAP_ROW_STEP = 44;
const MAP_BAR_H = 20;

export function MapAndReplay({
  mapping,
  replay,
  heldout6,
  nightlyScripts,
}: MapAndReplayProps) {
  const [activeSiteIdx, setActiveSiteIdx] = useState<number | null>(null);
  const activeSite = activeSiteIdx !== null ? mapping.perSite[activeSiteIdx] : null;
  const fastestReplay = replay.configs[replay.configs.length - 1];

  const mapSrTable = (
    <table>
      <caption>Deterministic site mapping footprint across five live sites</caption>
      <thead>
        <tr>
          <th scope="col">Site</th>
          <th scope="col">Pages crawled</th>
          <th scope="col">Map wall time</th>
          <th scope="col">Templates</th>
        </tr>
      </thead>
      <tbody>
        {mapping.perSite.map((s) => (
          <tr key={s.site}>
            <td>{s.site}</td>
            <td>{s.pages}</td>
            <td>{formatSecondsFixed(s.wallS, 1)}</td>
            <td>{s.templates}</td>
          </tr>
        ))}
      </tbody>
    </table>
  );

  return (
    <RailSection id="mapping-replay">
      <div className="max-w-[68ch]">
        <h2 className="d8-section-h2">Zero-model site mapping and sub-second replay.</h2>
        <p className="mt-3 text-base text-stone">
          Atlas crawls a website deterministically with {mapping.modelCalls} AI calls — respecting
          robots.txt and never submitting POST forms. Once a script is verified, exact repeats
          replay in under a second on a warm browser or direct HTTP fetch (
          {formatSecondsFixed(fastestReplay.medianS, 2)} median across {replay.rows} replays) with{" "}
          {replay.modelCalls} model calls.
        </p>
      </div>

      <div className="mt-6 space-y-6">
        {/* Panel A: Deterministic mapping */}
        <ChartFrame
          variant="solid"
          title="Deterministic site mapping (five live sites)"
          badge={`${formatUsd(mapping.usd)} · ${mapping.modelCalls} model calls`}
          badgeTone="sage"
          srTable={mapSrTable}
          caption={`Total across ${mapping.sites} sites (final map version per site): ${mapping.pages} pages mapped in ${mapping.wallMin} min with ${mapping.modelCalls} model calls (${formatUsd(mapping.usd)}). Each tick mark represents one crawled page.`}
        >
          {/* Desktop SVG */}
          <div className="hidden sm:block">
            <svg
              viewBox="0 0 880 278"
              width="100%"
              role="group"
              aria-labelledby="demo5-map-title demo5-map-desc"
              className="block w-full"
            >
              <title id="demo5-map-title">
                Five live sites mapped deterministically with zero model calls
              </title>
              <desc id="demo5-map-desc">
                Five bars showing deterministic crawl wall time for five sites, with one tick mark
                per page crawled. Total: {mapping.pages} pages in{" "}
                {formatSecondsFixed(mapping.wallS, 1)}, {mapping.modelCalls} model calls,{" "}
                {formatUsd(mapping.usd)}.
              </desc>

              {MAP_TICKS.map((tick) => {
                const tx = MAP_BAR_X0 + (tick / MAP_MAX_S) * MAP_BAR_W;
                return (
                  <g key={`map-tick-${tick}`}>
                    <line x1={tx} y1={14} x2={tx} y2={248} stroke="#2A231D" strokeWidth="1" />
                    <text
                      x={tx}
                      y={266}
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

              {mapping.perSite.map((site, idx) => {
                const y = MAP_ROW_Y0 + idx * MAP_ROW_STEP;
                const barW = Math.max(12, (site.wallS / MAP_MAX_S) * MAP_BAR_W);
                const isActive = activeSiteIdx === idx;
                const ticks = Array.from({ length: site.pages }, (_, tIdx) => {
                  const frac = (tIdx + 0.5) / site.pages;
                  return MAP_BAR_X0 + frac * barW;
                });

                return (
                  <g
                    key={site.site}
                    tabIndex={0}
                    role="button"
                    aria-pressed={isActive}
                    aria-label={`${site.shortSite}: ${site.pages} pages, ${formatSecondsFixed(site.wallS, 1)}`}
                    onMouseEnter={() => setActiveSiteIdx(idx)}
                    onMouseLeave={() => setActiveSiteIdx(null)}
                    onFocus={() => setActiveSiteIdx(idx)}
                    onBlur={() => setActiveSiteIdx(null)}
                    onClick={() => setActiveSiteIdx(isActive ? null : idx)}
                    onKeyDown={(e) => {
                      if (e.key === "Enter" || e.key === " ") {
                        e.preventDefault();
                        setActiveSiteIdx(isActive ? null : idx);
                      }
                    }}
                    style={{
                      cursor: "pointer",
                      opacity: activeSiteIdx !== null && !isActive ? 0.65 : 1,
                      transition: "opacity 120ms ease",
                    }}
                  >
                    <text
                      x={MAP_LABEL_X}
                      y={y + 14}
                      fill="#F4EFE8"
                      fontSize="11.5"
                      fontFamily="var(--font-plex), monospace"
                    >
                      {site.shortSite}
                    </text>

                    <rect
                      x={MAP_BAR_X0}
                      y={y}
                      width={MAP_BAR_W}
                      height={MAP_BAR_H}
                      rx={10}
                      fill="rgba(16, 13, 11, 0.8)"
                    />
                    <rect
                      x={MAP_BAR_X0}
                      y={y}
                      width={barW}
                      height={MAP_BAR_H}
                      rx={10}
                      fill={isActive ? "#6A5C51" : "#4A4038"}
                    />

                    {ticks.map((tx, tIdx) => (
                      <line
                        key={`${site.site}-p-${tIdx}`}
                        x1={tx}
                        y1={y + 4}
                        x2={tx}
                        y2={y + MAP_BAR_H - 4}
                        stroke={isActive ? "#F4EFE8" : "#16120F"}
                        strokeWidth={isActive ? "1.3" : "1"}
                      />
                    ))}

                    <text
                      x={MAP_BAR_X0 + barW + 10}
                      y={y + 14}
                      fill="#F4EFE8"
                      fontSize="11"
                      fontFamily="var(--font-plex), monospace"
                    >
                      {formatSecondsFixed(site.wallS, 1)} · {site.pages} pages · {site.templates}{" "}
                      templates
                    </text>
                  </g>
                );
              })}
            </svg>
          </div>

          {/* Mobile stacked bars */}
          <div className="space-y-3.5 sm:hidden">
            {mapping.perSite.map((site, idx) => {
              const widthPct = Math.min(100, (site.wallS / MAP_MAX_S) * 100);
              const isActive = activeSiteIdx === idx;
              return (
                <button
                  key={`m-${site.site}`}
                  type="button"
                  aria-pressed={isActive}
                  onClick={() => setActiveSiteIdx(isActive ? null : idx)}
                  className="block w-full text-left"
                >
                  <div className="flex items-baseline justify-between gap-2 font-data text-xs">
                    <span className="text-warm-ink">{site.shortSite}</span>
                    <span className="text-faint">{formatSecondsFixed(site.wallS, 1)}</span>
                  </div>
                  <div className="mt-1.5 h-4 w-full overflow-hidden rounded-full bg-bg">
                    <div
                      className="h-full rounded-full bg-baseline"
                      style={{ width: `${widthPct}%` }}
                      aria-hidden="true"
                    />
                  </div>
                  <p className="font-data mt-1 text-xs text-faint">
                    {site.pages} pages · {site.templates} templates
                  </p>
                </button>
              );
            })}
          </div>

          <div className="mt-4 border-t border-stage-border pt-3 font-data text-xs">
            {activeSite ? (
              <p className="text-warm-ink">
                {activeSite.site}: {activeSite.pages} pages,{" "}
                {formatSecondsFixed(activeSite.wallS, 1)}, {activeSite.templates} templates
                {activeSite.note ? ` — ${activeSite.note}` : ""}
              </p>
            ) : (
              <p className="text-faint">
                Hover or tap any site bar to inspect its crawl notes.
              </p>
            )}
          </div>
        </ChartFrame>

        {/* Panel B: Best replay performance */}
        <div className="grid grid-cols-1 gap-4 md:grid-cols-3">
          <div className="d8-stage p-5">
            <div className="font-data text-xs text-faint">Warm browser &amp; HTTP replay</div>
            <div className="d8-kpi-val mt-2 text-copper">
              {formatSecondsFixed(fastestReplay.medianS, 2)}
            </div>
            <p className="mt-1.5 text-xs leading-relaxed text-stone">
              Median across {fastestReplay.pass} replays with {replay.modelCalls} model calls (p90{" "}
              {formatSecondsFixed(fastestReplay.p90S, 2)}). Simple pages fetch over HTTP without
              launching a browser.
            </p>
          </div>

          <div className="d8-stage p-5">
            <div className="font-data text-xs text-faint">Unseen held-out repeats</div>
            <div className="d8-kpi-val mt-2 text-copper">
              {formatSecondsFixed(heldout6.warmZeroCallMedianS, 3)}
            </div>
            <p className="mt-1.5 text-xs leading-relaxed text-stone">
              Median for {formatRatio(heldout6.warmZeroCallCount, heldout6.warmN)} zero-call warm
              repeats ({formatRatio(heldout6.warmPass, heldout6.warmN)} of passing tasks,{" "}
              {formatSecondsFixed(heldout6.warmMedianS, 2)} overall).
            </p>
          </div>

          <div className="d8-stage p-5">
            <div className="font-data text-xs text-faint">Nightly drift check</div>
            <div className="d8-kpi-val mt-2 text-warm-ink">{nightlyScripts}</div>
            <p className="mt-1.5 text-xs leading-relaxed text-stone">
              Saved scripts replayed every night in CI with {replay.modelCalls} model calls to catch
              live layout changes automatically.
            </p>
          </div>
        </div>
      </div>
    </RailSection>
  );
}
