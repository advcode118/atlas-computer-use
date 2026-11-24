"use client";

import { useState } from "react";
import type { AtlasStats } from "@/lib/stats";
import { formatRatio } from "@/lib/format";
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
      detail:
        "Deterministic crawl with zero AI calls builds a versioned site map of templates, forms, links, and JSON endpoints.",
    },
    write: {
      label: "Write",
      status: "built",
      detail:
        "When no saved script matches, a model writes a parameterized Playwright script grounded in the map and runs it in an isolated runtime.",
    },
    verify: {
      label: "Verify",
      status: "built",
      detail:
        "Every text answer must appear verbatim on the live page (and downloaded files must match a recorded download) before it is accepted.",
    },
    save: {
      label: "Save",
      status: "built",
      detail:
        "Verified scripts are indexed by exact task and reusable parameter slots so later queries skip script generation.",
    },
    replay: {
      label: "Replay",
      status: "built",
      detail: `Exact repeats run locally over HTTP or a warm browser with 0 model calls. Nightly CI checks ${architecture.nightlyReplayScripts} saved scripts for drift.`,
    },
    abstain: {
      label: "I don't know",
      status: "safe exit",
      detail:
        "Whenever verification cannot confirm an answer on the page, Atlas stops and abstains rather than returning a hallucinated guess.",
    },
    look: {
      label: "Look fallback",
      status: "built · optional (off by default)",
      detail: `On a 10-task complex-docs test (${look.model}), turning on the optional live-page fallback reached ${formatRatio(look.afterPass, look.n)} with ${look.wrong} wrong answers (composite latest result across runs 1–3).`,
    },
  };

  const activeInfo = nodeDetails[selected];
  const fallbackBest = formatRatio(look.afterPass, look.n);

  const builtSummary = [
    "Zero-model site mapping (templates, forms, actions, and XHR endpoints) with versioned rollback",
    "Checked Playwright script generation in an isolated runtime when no saved route fits",
    "Strict verbatim page-text grounding and file-download verification — verify or abstain",
    "Exact-task and parameterized-slot script reuse with zero-call HTTP and warm-browser replay",
    "Optional live-page fallback for complex doc sites (off by default, 0 wrong answers)",
    `Nightly zero-call replay of ${architecture.nightlyReplayScripts} saved scripts to detect live site drift`,
  ];

  const srTable = (
    <table>
      <caption>Atlas pipeline stages and safety boundaries</caption>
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
          Every text answer must appear verbatim on the live page and every downloaded file must
          match a recorded download. If verification cannot confirm the result, Atlas abstains
          instead of guessing.
        </p>
      </div>

      <ChartFrame
        className="mt-6"
        variant="solid"
        title="Pipeline and safety boundaries"
        badge="solid = built · dashed = roadmap"
        srTable={srTable}
      >
        {/* Desktop horizontal flow SVG */}
        <div className="hidden md:block">
          <svg
            viewBox="0 0 880 272"
            width="100%"
            role="group"
            aria-labelledby="arch-desktop-title arch-desktop-desc"
            className="block w-full"
          >
            <title id="arch-desktop-title">Atlas system pipeline diagram</title>
            <desc id="arch-desktop-desc">
              Horizontal route from Map to Write to Verify to Save to Replay, with a copper replay
              arc on Replay for 0-call repeats, a downward exit from Verify to a hatched I
              don&apos;t know node, and an optional Look fallback below Write reaching{" "}
              {fallbackBest} tasks with {look.wrong} wrong.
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

            {/* Single clean repeat-request loop back into Replay */}
            <path
              d="M 830 68 V 32 H 770 V 66"
              fill="none"
              stroke="#E87A48"
              strokeWidth="2"
              markerEnd="url(#arrow-copper)"
            />
            <text
              x="798"
              y="22"
              textAnchor="middle"
              fill="#E87A48"
              fontSize="10.5"
              fontFamily="var(--font-plex), monospace"
            >
              repeat requests (0 model calls)
            </text>

            {/* Downward verify -> abstain edge */}
            <line
              x1="440"
              y1="124"
              x2="440"
              y2="184"
              stroke="#A89F95"
              strokeWidth="1.5"
              markerEnd="url(#arrow-stone)"
            />
            <text
              x="450"
              y="158"
              fill="#8A8177"
              fontSize="10"
              fontFamily="var(--font-plex), monospace"
            >
              not verified
            </text>

            {/* Downward write -> optional look fallback edge (solid muted: built, optional) */}
            <line
              x1="260"
              y1="124"
              x2="260"
              y2="184"
              stroke="#5C5046"
              strokeWidth="1.5"
              markerEnd="url(#arrow-stone)"
            />
            <text
              x="270"
              y="158"
              fill="#8A8177"
              fontSize="10"
              fontFamily="var(--font-plex), monospace"
            >
              optional
            </text>

            {/* Pipeline nodes */}
            {(
              [
                { key: "map", label: "Map", x: 18, sub: "no-model crawl", accent: "#4A4038" },
                { key: "write", label: "Write", x: 198, sub: "Playwright script", accent: "#4A4038" },
                { key: "verify", label: "Verify", x: 378, sub: "page text check", accent: "#6EE7B7" },
                { key: "save", label: "Save", x: 558, sub: "reusable script", accent: "#6EE7B7" },
                { key: "replay", label: "Replay", x: 738, sub: "HTTP / browser", accent: "#E87A48" },
              ] as const
            ).map((node) => {
              const isSel = selected === node.key;
              return (
                <g
                  key={node.key}
                  tabIndex={0}
                  role="button"
                  aria-pressed={isSel}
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
                x={646}
                y={142}
                width={220}
                height={26}
                rx={13}
                fill="#100D0B"
                stroke="#2A231D"
                strokeWidth="1"
              />
              <text
                x={756}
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
              aria-pressed={selected === "abstain"}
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
                y={188}
                width={124}
                height={56}
                rx={10}
                fill="url(#arch-abstain-hatch)"
                stroke={selected === "abstain" ? "#F4EFE8" : "#A89F95"}
                strokeWidth={selected === "abstain" ? "2" : "1.25"}
              />
              <rect x={390} y={204} width={100} height={24} rx={6} fill="#100D0B" />
              <text
                x={440}
                y={220}
                textAnchor="middle"
                fill="#F4EFE8"
                fontSize="11"
                fontFamily="var(--font-plex), monospace"
              >
                I don&apos;t know
              </text>
            </g>

            {/* Clean optional fallback node (solid muted border: built, off by default) */}
            <g
              tabIndex={0}
              role="button"
              aria-pressed={selected === "look"}
              aria-label="Inspect optional look fallback"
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
                x={142}
                y={188}
                width={220}
                height={56}
                rx={10}
                fill="#100D0B"
                stroke={selected === "look" ? "#F4EFE8" : "#5C5046"}
                strokeWidth={selected === "look" ? "1.75" : "1.25"}
              />
              <text
                x={252}
                y={212}
                textAnchor="middle"
                fill="#F4EFE8"
                fontSize="11.5"
                fontWeight="500"
                fontFamily="var(--font-plex), monospace"
              >
                Look fallback (optional)
              </text>
              <text
                x={252}
                y={230}
                textAnchor="middle"
                fill="#6EE7B7"
                fontSize="10"
                fontFamily="var(--font-plex), monospace"
              >
                {fallbackBest} complex tasks · {look.wrong} wrong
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
              { key: "save", label: "Save", sub: "reusable script", accent: "border-l-sage" },
              { key: "replay", label: "Replay", sub: "0-call repeat loop", accent: "border-l-copper" },
            ] as const
          ).map((step, idx) => (
            <div key={`m-arch-${step.key}`}>
              <button
                type="button"
                aria-pressed={selected === step.key}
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
                  aria-pressed={selected === "look"}
                  onClick={() => setSelected("look")}
                  className={`mt-2 ml-4 flex w-[calc(100%-1rem)] items-center justify-between rounded-xl border bg-bg px-3.5 py-2.5 text-left font-data text-xs ${
                    selected === "look" ? "border-warm-ink/50" : "border-[#5C5046]"
                  }`}
                >
                  <span className="text-warm-ink">Look fallback (optional)</span>
                  <span className="text-sage">
                    {fallbackBest} · {look.wrong} wrong
                  </span>
                </button>
              ) : null}
              {idx === 2 ? (
                <button
                  type="button"
                  aria-pressed={selected === "abstain"}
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
              Built today
            </h3>
            <ul className="mt-3 space-y-2.5 text-xs leading-relaxed text-stone">
              {builtSummary.map((item) => (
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
            <h3 className="text-sm font-semibold text-stone">Roadmap</h3>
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
