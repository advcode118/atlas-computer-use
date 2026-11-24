"use client";

import { useState } from "react";
import type { AtlasStats } from "@/lib/stats";
import { formatCi, formatRatio } from "@/lib/format";
import { RailSection } from "./Rail";
import { ChartFrame } from "./ChartFrame";
import { AbstainHatchPattern } from "./svg/Hatch";

interface ArchitectureProps {
  architecture: AtlasStats["architecture"];
  look: AtlasStats["lookFallback"];
}

type NodeKey = "map" | "write" | "verify" | "save" | "replay" | "abstain" | "look";

export function Architecture({ architecture, look }: ArchitectureProps) {
  const [selected, setSelected] = useState<NodeKey>("verify");

  const nodeDetails: Record<NodeKey, { label: string; status: string; detail: string }> = {
    map: {
      label: "Map",
      status: "built",
      detail: architecture.built[0] ?? "Deterministic crawl and no-model map.",
    },
    write: {
      label: "Write",
      status: "built",
      detail: architecture.built[1] ?? "Checked Playwright script written in an isolated runtime.",
    },
    verify: {
      label: "Verify",
      status: "built",
      detail: architecture.built[2] ?? "Answer checked verbatim against text actually on the page.",
    },
    save: {
      label: "Save",
      status: "built",
      detail: architecture.built[3] ?? "Saved scripts indexed by exact task and reusable shape.",
    },
    replay: {
      label: "Replay",
      status: "built",
      detail: `${architecture.built[4] ?? "HTTP and browser replay tier."} Nightly check: ${architecture.nightlyReplayBadge}.`,
    },
    abstain: {
      label: "I don't know",
      status: "built · safe refusal",
      detail: look.safetyExample,
    },
    look: {
      label: "Look fallback ladder",
      status: look.prTag,
      detail: `${formatRatio(look.beforePass, look.n)} -> ${formatRatio(look.v1Pass, look.n)} -> ${formatRatio(look.afterPass, look.n)} (${look.wrong} wrong, 95% CI ${formatCi(look.ci95)}). Average extra cost per escalation: +${look.extraCallsMean} calls, +${look.extraSMean} s. ${look.compositeNote}`,
    },
  };

  const activeInfo = nodeDetails[selected];
  const rungBefore = formatRatio(look.beforePass, look.n);
  const rungV1 = formatRatio(look.v1Pass, look.n);
  const rungAfter = formatRatio(look.afterPass, look.n);

  const srTable = (
    <table>
      <caption>Atlas pipeline stages, status, and look fallback ladder</caption>
      <thead>
        <tr>
          <th scope="col">Stage</th>
          <th scope="col">Status</th>
          <th scope="col">Details</th>
        </tr>
      </thead>
      <tbody>
        {(Object.keys(nodeDetails) as NodeKey[]).map((key) => (
          <tr key={key}>
            <td>{nodeDetails[key].label}</td>
            <td>{nodeDetails[key].status}</td>
            <td>{nodeDetails[key].detail}</td>
          </tr>
        ))}
        {architecture.roadmapNotBuilt.map((item) => (
          <tr key={item}>
            <td>Roadmap</td>
            <td>not built yet</td>
            <td>{item}</td>
          </tr>
        ))}
      </tbody>
    </table>
  );

  return (
    <RailSection id="how-it-works">
      <div className="max-w-[68ch]">
        <h2 className="d8-section-h2">
          How Atlas works: map, write, verify, save, replay — with an &ldquo;I don&apos;t know&rdquo;
          exit.
        </h2>
        <p className="mt-3 text-base text-stone">
          Solid boxes are built and running today; dashed boxes are on the roadmap. Every text answer
          must appear verbatim on the page (a downloaded file must match a recorded download) — when verification cannot confirm it, Atlas stops and
          abstains instead of guessing.
        </p>
      </div>

      <ChartFrame
        className="mt-6"
        variant="solid"
        title="Pipeline and safety boundaries"
        badge="solid = built · dashed = roadmap"
        srTable={srTable}
        caption={`Optional look fallback evaluation (${look.model}): ${look.taskSet}. Merged in PR ${look.prNumber}, off by default. ${look.compositeNote}`}
      >
        {/* Desktop horizontal flow SVG */}
        <div className="hidden md:block">
          <svg
            viewBox="0 0 880 326"
            width="100%"
            role="img"
            aria-labelledby="arch-desktop-title arch-desktop-desc"
            className="block w-full"
          >
            <title id="arch-desktop-title">Atlas system pipeline diagram</title>
            <desc id="arch-desktop-desc">
              Horizontal route from Map to Write to Verify to Save to Replay, with a copper replay
              loop between Save and Replay, a downward exit from Verify to a hatched I don&apos;t
              know node, and a look fallback ladder (merged, off by default) below Write progressing{" "}
              {rungBefore} to {rungV1} to {rungAfter}.
            </desc>
            <defs>
              <AbstainHatchPattern id="arch-abstain-hatch" />
              <marker
                id="arrow-stone"
                viewBox="0 0 8 8"
                refX="7"
                refY="4"
                markerWidth="6"
                markerHeight="6"
                orient="auto"
              >
                <path d="M 0 1 L 7 4 L 0 7 z" fill="#A89F95" />
              </marker>
              <marker
                id="arrow-sage"
                viewBox="0 0 8 8"
                refX="7"
                refY="4"
                markerWidth="6"
                markerHeight="6"
                orient="auto"
              >
                <path d="M 0 1 L 7 4 L 0 7 z" fill="#6EE7B7" />
              </marker>
              <marker
                id="arrow-copper"
                viewBox="0 0 8 8"
                refX="7"
                refY="4"
                markerWidth="6"
                markerHeight="6"
                orient="auto"
              >
                <path d="M 0 1 L 7 4 L 0 7 z" fill="#E87A48" />
              </marker>
            </defs>

            {/* Primary horizontal edges */}
            <line
              x1="142"
              y1="96"
              x2="196"
              y2="96"
              stroke="#A89F95"
              strokeWidth="1.75"
              markerEnd="url(#arrow-stone)"
            />
            <line
              x1="322"
              y1="96"
              x2="376"
              y2="96"
              stroke="#A89F95"
              strokeWidth="1.75"
              markerEnd="url(#arrow-stone)"
            />
            <line
              x1="502"
              y1="96"
              x2="556"
              y2="96"
              stroke="#6EE7B7"
              strokeWidth="1.75"
              markerEnd="url(#arrow-sage)"
            />
            <line
              x1="682"
              y1="96"
              x2="736"
              y2="96"
              stroke="#E87A48"
              strokeWidth="1.75"
              markerEnd="url(#arrow-copper)"
            />

            {/* Copper reuse loop: save -> replay */}
            <path
              d="M 620 68 V 32 H 800 V 66"
              fill="none"
              stroke="#E87A48"
              strokeWidth="2"
              markerEnd="url(#arrow-copper)"
            />
            <text
              x="710"
              y="22"
              textAnchor="middle"
              fill="#E87A48"
              fontSize="10.5"
              fontFamily="var(--font-plex), monospace"
            >
              saved-route replay loop (0 model calls)
            </text>

            {/* Downward verify -> abstain edge */}
            <line
              x1="440"
              y1="124"
              x2="440"
              y2="188"
              stroke="#A89F95"
              strokeWidth="1.5"
              markerEnd="url(#arrow-stone)"
            />
            <text
              x="450"
              y="160"
              fill="#8A8177"
              fontSize="10"
              fontFamily="var(--font-plex), monospace"
            >
              not verified
            </text>

            {/* Downward write -> look fallback dashed edge */}
            <line
              x1="260"
              y1="124"
              x2="260"
              y2="168"
              stroke="#8A8177"
              strokeWidth="1.5"
              strokeDasharray="4 3"
              markerEnd="url(#arrow-stone)"
            />

            {/* Pipeline nodes */}
            {(
              [
                { key: "map", label: "Map", x: 18, sub: "no-model crawl", accent: "#4A4038" },
                { key: "write", label: "Write", x: 198, sub: "Playwright script", accent: "#4A4038" },
                { key: "verify", label: "Verify", x: 378, sub: "page text check", accent: "#6EE7B7" },
                { key: "save", label: "Save", x: 558, sub: "exact + slots", accent: "#6EE7B7" },
                { key: "replay", label: "Replay", x: 738, sub: "HTTP / browser", accent: "#E87A48" },
              ] as const
            ).map((node) => {
              const isSel = selected === node.key;
              return (
                <g
                  key={node.key}
                  tabIndex={0}
                  role="button"
                  aria-label={`Inspect ${node.label} stage`}
                  onClick={() => setSelected(node.key)}
                  onFocus={() => setSelected(node.key)}
                  onKeyDown={(e) => {
                    if (e.key === "Enter" || e.key === " ") {
                      e.preventDefault();
                      setSelected(node.key);
                    }
                  }}
                  style={{ cursor: "pointer" }}
                >
                  <rect
                    x={node.x}
                    y={68}
                    width={124}
                    height={56}
                    rx={10}
                    fill="#100D0B"
                    stroke={isSel ? "#F4EFE8" : "#2A231D"}
                    strokeWidth={isSel ? "2" : "1.25"}
                  />
                  <rect x={node.x + 12} y={68} width={100} height={3} rx={2} fill={node.accent} />
                  <text
                    x={node.x + 62}
                    y={94}
                    textAnchor="middle"
                    fill="#F4EFE8"
                    fontSize="12.5"
                    fontWeight="500"
                    fontFamily="var(--font-plex), monospace"
                  >
                    {node.label}
                  </text>
                  <text
                    x={node.x + 62}
                    y={111}
                    textAnchor="middle"
                    fill="#8A8177"
                    fontSize="9.5"
                    fontFamily="var(--font-plex), monospace"
                  >
                    {node.sub}
                  </text>
                </g>
              );
            })}

            {/* Nightly replay pill below replay node */}
            <g>
              <rect
                x={658}
                y={142}
                width={204}
                height={26}
                rx={13}
                fill="#100D0B"
                stroke="#2A231D"
                strokeWidth="1"
              />
              <text
                x={760}
                y={159}
                textAnchor="middle"
                fill="#F4EFE8"
                fontSize="9.5"
                fontFamily="var(--font-plex), monospace"
              >
                {architecture.nightlyReplayBadge}
              </text>
            </g>

            {/* Abstain terminal node */}
            <g
              tabIndex={0}
              role="button"
              aria-label="Inspect I don't know exit node"
              onClick={() => setSelected("abstain")}
              onFocus={() => setSelected("abstain")}
              onKeyDown={(e) => {
                if (e.key === "Enter" || e.key === " ") {
                  e.preventDefault();
                  setSelected("abstain");
                }
              }}
              style={{ cursor: "pointer" }}
            >
              <rect
                x={378}
                y={192}
                width={124}
                height={52}
                rx={10}
                fill="url(#arch-abstain-hatch)"
                stroke={selected === "abstain" ? "#F4EFE8" : "#A89F95"}
                strokeWidth={selected === "abstain" ? "2" : "1.25"}
              />
              <rect x={390} y={206} width={100} height={24} rx={6} fill="#100D0B" />
              <text
                x={440}
                y={222}
                textAnchor="middle"
                fill="#F4EFE8"
                fontSize="11"
                fontFamily="var(--font-plex), monospace"
              >
                I don&apos;t know
              </text>
            </g>

            {/* Look fallback ladder */}
            <g
              tabIndex={0}
              role="button"
              aria-label="Inspect look fallback ladder"
              onClick={() => setSelected("look")}
              onFocus={() => setSelected("look")}
              onKeyDown={(e) => {
                if (e.key === "Enter" || e.key === " ") {
                  e.preventDefault();
                  setSelected("look");
                }
              }}
              style={{ cursor: "pointer" }}
            >
              <rect
                x={18}
                y={172}
                width={340}
                height={138}
                rx={14}
                fill="#100D0B"
                stroke={selected === "look" ? "#F4EFE8" : "#2A231D"}
                strokeWidth={selected === "look" ? "1.75" : "1.25"}
              />
              <text
                x={32}
                y={193}
                fill="#F4EFE8"
                fontSize="11"
                fontWeight="500"
                fontFamily="var(--font-plex), monospace"
              >
                Look fallback ladder (optional)
              </text>
              <text
                x={32}
                y={209}
                fill="#8A8177"
                fontSize="9.5"
                fontFamily="var(--font-plex), monospace"
              >
                {look.prTag}
              </text>

              {[
                { x: 32, score: rungBefore, label: "before" },
                { x: 136, score: rungV1, label: "ladder v1" },
                { x: 240, score: rungAfter, label: "+ fix" },
              ].map((rung, idx) => (
                <g key={rung.label}>
                  <rect
                    x={rung.x}
                    y={222}
                    width={84}
                    height={46}
                    rx={8}
                    fill="#171310"
                    stroke="#2A231D"
                    strokeWidth="1"
                  />
                  <text
                    x={rung.x + 42}
                    y={242}
                    textAnchor="middle"
                    fill="#F4EFE8"
                    fontSize="12"
                    fontWeight="500"
                    fontFamily="var(--font-plex), monospace"
                  >
                    {rung.score}
                  </text>
                  <text
                    x={rung.x + 42}
                    y={258}
                    textAnchor="middle"
                    fill="#8A8177"
                    fontSize="9.5"
                    fontFamily="var(--font-plex), monospace"
                  >
                    {rung.label}
                  </text>
                  {idx < 2 ? (
                    <text
                      x={rung.x + 94}
                      y={248}
                      textAnchor="middle"
                      fill="#8A8177"
                      fontSize="12"
                      fontFamily="var(--font-plex), monospace"
                    >
                      →
                    </text>
                  ) : null}
                </g>
              ))}

              <text
                x={32}
                y={292}
                fill="#8A8177"
                fontSize="9.5"
                fontFamily="var(--font-plex), monospace"
              >
                {look.wrong} wrong · CI {formatCi(look.ci95)} · +{look.extraCallsMean} calls / +
                {look.extraSMean} s
              </text>
            </g>
          </svg>
        </div>

        {/* Mobile vertical flow */}
        <div className="space-y-2 md:hidden">
          {(
            [
              { key: "map", label: "Map", sub: "no-model crawl", accent: "border-l-baseline" },
              { key: "write", label: "Write", sub: "Playwright script", accent: "border-l-baseline" },
              { key: "verify", label: "Verify", sub: "page text check", accent: "border-l-sage" },
              { key: "save", label: "Save", sub: "exact + reusable slots", accent: "border-l-sage" },
              { key: "replay", label: "Replay", sub: "saved-route loop (0 calls)", accent: "border-l-copper" },
            ] as const
          ).map((step, idx) => (
            <div key={`m-arch-${step.key}`}>
              <button
                type="button"
                onClick={() => setSelected(step.key)}
                className={`flex w-full items-center justify-between rounded-xl border border-l-4 bg-bg px-3.5 py-2.5 text-left ${step.accent} ${
                  selected === step.key ? "border-warm-ink/50" : "border-stage-border"
                }`}
              >
                <span className="font-data text-xs font-medium text-warm-ink">{step.label}</span>
                <span className="font-data text-[11px] text-faint">{step.sub}</span>
              </button>
              {idx === 1 ? (
                <button
                  type="button"
                  onClick={() => setSelected("look")}
                  className={`mt-2 ml-4 block w-[calc(100%-1rem)] rounded-xl border bg-bg px-3.5 py-2.5 text-left ${
                    selected === "look" ? "border-warm-ink/50" : "border-stage-border"
                  }`}
                >
                  <div className="flex flex-wrap items-center justify-between gap-2 font-data text-xs">
                    <span className="text-warm-ink">Look fallback ladder</span>
                    <span className="text-[11px] text-faint">{look.prTag}</span>
                  </div>
                  <p className="font-data mt-1 text-xs text-stone">
                    {rungBefore} → {rungV1} → {rungAfter} ({look.wrong} wrong, CI{" "}
                    {formatCi(look.ci95)})
                  </p>
                </button>
              ) : null}
              {idx === 2 ? (
                <button
                  type="button"
                  onClick={() => setSelected("abstain")}
                  className={`mt-2 ml-4 flex w-[calc(100%-1rem)] items-center gap-2 rounded-xl border bg-bg px-3.5 py-2 text-left font-data text-xs text-warm-ink ${
                    selected === "abstain" ? "border-warm-ink/50" : "border-stage-border"
                  }`}
                >
                  <span className="abstain-swatch" aria-hidden="true" />
                  <span>I don&apos;t know (unverified exit)</span>
                </button>
              ) : null}
            </div>
          ))}
          <p className="font-data pt-1 text-xs text-faint">
            Nightly CI: <span className="text-warm-ink">{architecture.nightlyReplayBadge}</span>
          </p>
        </div>

        {/* Focused stage detail strip */}
        <div className="mt-5 rounded-xl border border-stage-border bg-bg px-4 py-3 text-xs">
          <div className="flex flex-wrap items-center gap-2">
            <span className="font-semibold text-warm-ink">{activeInfo.label}</span>
            <span className="font-data rounded-full border border-stage-border bg-surface px-2.5 py-0.5 text-[11px] text-stone">
              {activeInfo.status}
            </span>
          </div>
          <p className="mt-1.5 leading-relaxed text-stone">{activeInfo.detail}</p>
        </div>

        {/* Built vs Roadmap two-column cards */}
        <div className="mt-5 grid grid-cols-1 gap-4 lg:grid-cols-2">
          <div className="rounded-2xl border border-stage-border bg-bg p-4 sm:p-5">
            <h3 className="flex items-center gap-2 text-sm font-semibold text-warm-ink">
              <span aria-hidden="true" className="h-2 w-2 rounded-full bg-sage" />
              Built today (solid)
            </h3>
            <ul className="mt-3 space-y-2.5 text-xs leading-relaxed text-stone">
              {architecture.built.map((item) => (
                <li
                  key={item}
                  className="border-t border-stage-border pt-2.5 first:border-t-0 first:pt-0"
                >
                  {item}
                </li>
              ))}
            </ul>
          </div>
          <div className="rounded-2xl border border-dashed border-stone/35 bg-bg p-4 sm:p-5">
            <h3 className="text-sm font-semibold text-stone">Roadmap — not built yet (dashed)</h3>
            <ul className="mt-3 space-y-2.5 text-xs leading-relaxed text-faint">
              {architecture.roadmapNotBuilt.map((item) => (
                <li
                  key={item}
                  className="border-t border-stage-border pt-2.5 first:border-t-0 first:pt-0"
                >
                  {item}
                </li>
              ))}
            </ul>
          </div>
        </div>
      </ChartFrame>
    </RailSection>
  );
}
