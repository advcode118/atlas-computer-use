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
  replayModel: string;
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

const REPLAY_MAX_S = 2.5;
const REPLAY_TICKS = [0, 0.5, 1.0, 1.5, 2.0, 2.5];
const REPLAY_LABEL_X = 4;
const REPLAY_BAR_X0 = 236;
const REPLAY_BAR_W = 368;
const REPLAY_ROW_Y0 = 28;
const REPLAY_ROW_STEP = 48;
const REPLAY_BAR_H = 22;

export function MapAndReplay({
  mapping,
  replay,
  heldout6,
  replayModel,
  nightlyScripts,
}: MapAndReplayProps) {
  const [activeSiteIdx, setActiveSiteIdx] = useState<number | null>(null);
  const activeSite = activeSiteIdx !== null ? mapping.perSite[activeSiteIdx] : null;

  const mapSrTable = (
    <table>
      <caption>Deterministic site mapping footprint across five demo sites</caption>
      <thead>
        <tr>
          <th scope="col">Site</th>
          <th scope="col">Pages crawled</th>
          <th scope="col">Map wall time</th>
          <th scope="col">Templates</th>
          <th scope="col">Map version</th>
        </tr>
      </thead>
      <tbody>
        {mapping.perSite.map((s) => (
          <tr key={s.site}>
            <td>{s.site}</td>
            <td>{s.pages}</td>
            <td>{formatSecondsFixed(s.wallS, 1)}</td>
            <td>{s.templates}</td>
            <td>v{s.mapVersion}</td>
          </tr>
        ))}
      </tbody>
    </table>
  );

  const replaySrTable = (
    <table>
      <caption>Zero-call replay bench ({replay.rows} saved dev3 scripts, {replayModel})</caption>
      <thead>
        <tr>
          <th scope="col">Configuration</th>
          <th scope="col">Pass</th>
          <th scope="col">Model calls</th>
          <th scope="col">Median s</th>
          <th scope="col">p90 s</th>
        </tr>
      </thead>
      <tbody>
        {replay.configs.map((cfg) => (
          <tr key={cfg.config}>
            <td>{cfg.config}</td>
            <td>{cfg.pass}</td>
            <td>{replay.modelCalls}</td>
            <td>{formatSecondsFixed(cfg.medianS, 2)}</td>
            <td>{formatSecondsFixed(cfg.p90S, 2)}</td>
          </tr>
        ))}
      </tbody>
    </table>
  );

  return (
    <RailSection id="mapping-replay">
      <div className="max-w-[68ch]">
        <h2 className="d8-section-h2">
          Mapping a site costs {formatUsd(mapping.usd)} in model calls, and saved scripts replay in
          under a second.
        </h2>
        <p className="mt-3 text-base text-stone">
          Atlas crawls a website deterministically with no AI model calls — respecting robots.txt,
          never submitting forms, with a {mapping.crawlBudgetS} s crawl budget (PR{" "}
          {mapping.crawlBudgetPr}); the budget stops the crawl, and the total map
          time below also includes building and checking the map afterwards. Once a route is saved, exact repeats usually replay
          with {replay.modelCalls} model calls ({formatRatio(heldout6.warmZeroCallCount, heldout6.warmN)}{" "}
          on the newest held-out set; the rest used a few calls to re-check or repair), and{" "}
          {nightlyScripts} saved scripts replay nightly to catch site drift.
        </p>
      </div>

      {/* Compact details line */}
      <div className="font-data mt-5 flex flex-wrap items-center gap-2 text-xs text-faint">
        <span className="rounded-full border border-stage-border bg-surface px-3 py-1 text-warm-ink">
          {mapping.sites} sites · {mapping.pages} pages · {mapping.modelCalls} model calls (
          {formatUsd(mapping.usd)})
        </span>
        <span className="rounded-full border border-stage-border bg-surface px-3 py-1">
          Replay bench: {replay.rows} saved scripts, {replay.modelCalls} calls
        </span>
        <span className="rounded-full border border-stage-border bg-surface px-3 py-1">
          Nightly check: {nightlyScripts} saved scripts, {replay.modelCalls} calls
        </span>
      </div>

      <div className="mt-6 space-y-6">
        {/* Panel A: Deterministic mapping */}
        <ChartFrame
          variant="solid"
          title="Deterministic site mapping (five demo sites)"
          badge={`${formatUsd(mapping.usd)} · ${mapping.modelCalls} model calls`}
          badgeTone="sage"
          srTable={mapSrTable}
          caption={
            <div className="space-y-1">
              <p>
                Built {mapping.date}. Each light tick mark on a bar represents one page crawled.
                First-contact time on unseen sites (heldout5): {mapping.firstContactSummary}.
              </p>
              <p>{mapping.caveat}</p>
            </div>
          }
        >
          {/* Desktop SVG */}
          <div className="hidden sm:block">
            <svg
              viewBox="0 0 880 278"
              width="100%"
              role="img"
              aria-labelledby="demo5-map-title demo5-map-desc"
              className="block w-full"
            >
              <title id="demo5-map-title">
                Five demo sites mapped deterministically with zero model calls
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
                  onClick={() => setActiveSiteIdx(isActive ? null : idx)}
                  className="block w-full text-left"
                >
                  <div className="flex items-baseline justify-between gap-2 font-data text-xs">
                    <span className="text-warm-ink">{site.shortSite}</span>
                    <span className="text-faint">
                      {formatSecondsFixed(site.wallS, 1)}, v{site.mapVersion}
                    </span>
                  </div>
                  <div className="mt-1.5 h-4 w-full overflow-hidden rounded-full bg-bg">
                    <svg
                      viewBox="0 0 200 16"
                      width="100%"
                      height="16"
                      preserveAspectRatio="none"
                      role="img"
                      aria-label={`${site.shortSite}: ${site.pages} pages crawled`}
                    >
                      <title>{site.shortSite}</title>
                      <desc>
                        {site.pages} pages crawled in {formatSecondsFixed(site.wallS, 1)}
                      </desc>
                      <rect
                        x={0}
                        y={0}
                        width={widthPct * 2}
                        height={16}
                        fill={isActive ? "#6A5C51" : "#4A4038"}
                      />
                      {Array.from({ length: site.pages }, (_, tIdx) => {
                        const tx = ((tIdx + 0.5) / site.pages) * (widthPct * 2);
                        return (
                          <line
                            key={tIdx}
                            x1={tx}
                            y1={3}
                            x2={tx}
                            y2={13}
                            stroke={isActive ? "#F4EFE8" : "#16120F"}
                            strokeWidth="1"
                          />
                        );
                      })}
                    </svg>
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
                {formatSecondsFixed(activeSite.wallS, 1)}, {activeSite.templates} templates (map v
                {activeSite.mapVersion})
                {activeSite.note ? ` — ${activeSite.note}` : ""}
              </p>
            ) : (
              <p className="text-faint">
                Hover, tap, or press Enter on any site bar to read its crawl notes.
              </p>
            )}
          </div>

          <div className="mt-3 flex flex-wrap gap-x-6 gap-y-1 border-t border-stage-border pt-3 font-data text-xs text-warm-ink">
            <span>Total: {mapping.pages} pages</span>
            <span>
              {formatSecondsFixed(mapping.wallS, 1)} ({mapping.wallMin} min)
            </span>
            <span>{mapping.modelCalls} model calls</span>
            <span className="text-sage">{formatUsd(mapping.usd)}</span>
          </div>

          <div className="mt-3 rounded-xl border border-stage-border bg-bg px-3.5 py-2.5 text-xs">
            <span className="font-medium text-warm-ink">
              Unseen-site first contact (heldout6, {heldout6.sites} sites, {heldout6.crawlBudgetS} s
              crawl budget):
            </span>{" "}
            <span className="font-data text-stone">
              {formatSecondsFixed(heldout6.phaseAFirstVisitMedianS, 2)} first-visit median incl.
              0-model map · {formatSecondsFixed(heldout6.automapMedianS, 1)} map median.
            </span>
          </div>
        </ChartFrame>

        {/* Panel B: Zero-call replay bench */}
        <ChartFrame
          variant="solid"
          title="Zero-call replay speed across four runtime tiers"
          badge={`${replay.rows} saved scripts · ${replay.modelCalls} model calls`}
          badgeTone="copper"
          srTable={replaySrTable}
          caption={`All ${replay.rows} saved dev3 scripts (${replayModel}) replayed with ${replay.modelCalls} model calls across every tier. Warm + HTTP tier serves simple pages without launching a browser. Separately, GitHub Actions replays ${nightlyScripts} saved scripts nightly with ${replay.modelCalls} model calls.`}
        >
          <div className="hidden sm:block">
            <svg
              viewBox="0 0 880 242"
              width="100%"
              role="img"
              aria-labelledby="replay-ladder-title replay-ladder-desc"
              className="block w-full"
            >
              <title id="replay-ladder-title">
                Zero-call replay ladder across four browser and HTTP tiers
              </title>
              <desc id="replay-ladder-desc">
                Descending copper bars on a linear 0 to {REPLAY_MAX_S} second scale showing median
                replay wall time for all four tiers, each passing {replay.rows}/{replay.rows} with{" "}
                {replay.modelCalls} model calls.
              </desc>

              {REPLAY_TICKS.map((tick) => {
                const tx = REPLAY_BAR_X0 + (tick / REPLAY_MAX_S) * REPLAY_BAR_W;
                return (
                  <g key={`rep-tick-${tick}`}>
                    <line x1={tx} y1={14} x2={tx} y2={212} stroke="#2A231D" strokeWidth="1" />
                    <text
                      x={tx}
                      y={230}
                      textAnchor="middle"
                      fill="#8A8177"
                      fontSize="10.5"
                      fontFamily="var(--font-plex), monospace"
                    >
                      {tick.toFixed(1)}s
                    </text>
                  </g>
                );
              })}

              {replay.configs.map((cfg, idx) => {
                const y = REPLAY_ROW_Y0 + idx * REPLAY_ROW_STEP;
                const barW = Math.max(12, (cfg.medianS / REPLAY_MAX_S) * REPLAY_BAR_W);
                const isFastest = idx === replay.configs.length - 1;

                return (
                  <g key={cfg.config}>
                    <text
                      x={REPLAY_LABEL_X}
                      y={y + 13}
                      fill={isFastest ? "#E87A48" : "#F4EFE8"}
                      fontSize="11.5"
                      fontWeight={isFastest ? "500" : "400"}
                      fontFamily="var(--font-plex), monospace"
                    >
                      {cfg.shortLabel}
                    </text>
                    {cfg.detailNote ? (
                      <text
                        x={REPLAY_LABEL_X}
                        y={y + 27}
                        fill="#8A8177"
                        fontSize="9.5"
                        fontFamily="var(--font-plex), monospace"
                      >
                        {cfg.detailNote}
                      </text>
                    ) : null}

                    <rect
                      x={REPLAY_BAR_X0}
                      y={y}
                      width={REPLAY_BAR_W}
                      height={REPLAY_BAR_H}
                      rx={11}
                      fill="rgba(16, 13, 11, 0.8)"
                    />
                    <rect
                      x={REPLAY_BAR_X0}
                      y={y}
                      width={barW}
                      height={REPLAY_BAR_H}
                      rx={11}
                      fill="#E87A48"
                    />

                    <text
                      x={REPLAY_BAR_X0 + barW + 10}
                      y={y + 11}
                      fill={isFastest ? "#E87A48" : "#F4EFE8"}
                      fontSize="11.5"
                      fontWeight={isFastest ? "500" : "400"}
                      fontFamily="var(--font-plex), monospace"
                    >
                      {formatSecondsFixed(cfg.medianS, 2)} ({cfg.pass}, {replay.modelCalls} calls)
                    </text>
                    <text
                      x={REPLAY_BAR_X0 + barW + 10}
                      y={y + 25}
                      fill="#8A8177"
                      fontSize="10"
                      fontFamily="var(--font-plex), monospace"
                    >
                      p90 {formatSecondsFixed(cfg.p90S, 2)}
                    </text>
                  </g>
                );
              })}
            </svg>
          </div>

          {/* Mobile list */}
          <div className="space-y-4 sm:hidden">
            {replay.configs.map((cfg, idx) => {
              const widthPct = Math.min(100, (cfg.medianS / REPLAY_MAX_S) * 100);
              const isFastest = idx === replay.configs.length - 1;
              return (
                <div key={`m-${cfg.config}`}>
                  <div className="flex items-baseline justify-between gap-2 font-data text-xs">
                    <span className={isFastest ? "font-medium text-copper" : "text-warm-ink"}>
                      {cfg.shortLabel}
                    </span>
                    <span className={isFastest ? "font-medium text-copper" : "text-warm-ink"}>
                      {formatSecondsFixed(cfg.medianS, 2)}
                    </span>
                  </div>
                  <div className="mt-1.5 h-3.5 w-full overflow-hidden rounded-full bg-bg">
                    <div
                      className="h-full rounded-full bg-copper"
                      style={{ width: `${widthPct}%` }}
                      aria-hidden="true"
                    />
                  </div>
                  <p className="font-data mt-1 text-xs text-faint">
                    {cfg.pass}, {replay.modelCalls} calls, p90 {formatSecondsFixed(cfg.p90S, 2)}
                    {cfg.detailNote ? ` (${cfg.detailNote})` : ""}
                  </p>
                </div>
              );
            })}
          </div>

          <div className="mt-4 rounded-xl border border-stage-border bg-bg px-3.5 py-2.5 text-xs">
            <span className="font-medium text-warm-ink">
              Unseen-site warm replay (heldout6, {heldout6.model}):
            </span>{" "}
            <span className="font-data text-copper-soft">
              {formatSecondsFixed(heldout6.warmMedianS, 2)} median
            </span>
            <span className="font-data text-stone">
              {" "}
              · {formatRatio(heldout6.warmPass, heldout6.warmN)} of passing tasks (not{" "}
              {formatRatio(heldout6.warmPass, heldout6.n)} end to end) ·{" "}
              {formatRatio(heldout6.warmZeroCallCount, heldout6.warmN)} with 0 model calls (0-call
              median {formatSecondsFixed(heldout6.warmZeroCallMedianS, 3)}).
            </span>
          </div>
        </ChartFrame>
      </div>
    </RailSection>
  );
}
