"use client";

import { useState } from "react";

/* -------------------------------------------------------------------------- */
/* 3. Interactive Architecture Pipeline Diagram (Atlas + Compass)             */
/* -------------------------------------------------------------------------- */
export function ArchitectureFlow() {
  const [step, setStep] = useState<string>("compile");
  const nodes: Record<string, { title: string; detail: string }> = {
    map: {
      title: "1. First-Contact Automap",
      detail: "Probes robots.txt and page structure on the first visit (~0.5s), clustering DOM templates so the writer sees clean selectors instead of raw noise.",
    },
    write: {
      title: "2. AST-Guarded Script + Verifier",
      detail: "Writes one minimal Playwright script, rejects unsafe/off-site code statically before execution, and requires a separate verifier to quote every answer verbatim from the live page.",
    },
    compile: {
      title: "3. HTTP & DOM Cache Compilation (0.38s · $0)",
      detail: "Suitable read-only routes compile into direct HTTP GET + HTML parsing (0.2s–0.4s); interactive SPAs stay on the warm Chromium worker (0.6s–1.3s). Both run with 0 LLM calls.",
    },
    compass: {
      title: "4. Compass Multi-Site Orchestrator",
      detail: "Decomposes 2–4 site goals into parallel Atlas leaves, computes grounded dates/sums deterministically, caches verified multi-site plans (0.36s · $0), and blocks unapproved commits.",
    },
  };

  const boxes = [
    { id: "map", x: 14, y: 42, w: 112, label: "1. Automap", sub: "robots + DOM", col: "#e87a48" },
    { id: "write", x: 148, y: 42, w: 124, label: "2. Guard + Verify", sub: "0 false accepts", col: "#e87a48" },
    { id: "compile", x: 294, y: 42, w: 124, label: "3. Warm Replay", sub: "0.38s · $0.00", col: "#e87a48" },
    { id: "compass", x: 148, y: 152, w: 270, label: "4. Compass Multi-Site + Safety Gates", sub: "parallel leaves · math · 0.36s cached", col: "#6ee7b7" },
  ];

  return (
    <div className="rounded-lg border border-stage-border bg-surface p-5 sm:p-6">
      <h3 className="text-lg font-semibold text-warm-ink">How Atlas &amp; Compass work together</h3>
      <p className="mt-0.5 text-xs text-stone">
        Click any stage in the pipeline to see how first-visit verification turns into sub-second replay.
      </p>

      <svg viewBox="0 0 434 226" className="mt-3 h-auto w-full" role="img" aria-label="Atlas and Compass architecture diagram">
        <defs>
          <marker id="arr" viewBox="0 0 10 10" refX="8" refY="5" markerWidth="6" markerHeight="6" orient="auto">
            <path d="M 0 1 L 10 5 L 0 9 z" fill="#8a8177" />
          </marker>
        </defs>

        <text x={14} y={24} fill="#e87a48" fontSize="10" fontFamily="var(--font-d8-mono)">ATLAS · SINGLE-SITE COMPILER</text>
        <text x={148} y={138} fill="#6ee7b7" fontSize="10" fontFamily="var(--font-d8-mono)">COMPASS · MULTI-SITE ORCHESTRATOR</text>

        {/* Arrows */}
        <line x1={126} y1={70} x2={146} y2={70} stroke="#8a8177" strokeWidth={1.5} markerEnd="url(#arr)" />
        <line x1={272} y1={70} x2={292} y2={70} stroke="#8a8177" strokeWidth={1.5} markerEnd="url(#arr)" />
        <path d="M 283 152 L 283 118 L 356 118 L 356 100" fill="none" stroke="#6ee7b7" strokeWidth={1.5} strokeDasharray="4 3" markerEnd="url(#arr)" />

        {boxes.map((b) => {
          const sel = step === b.id;
          return (
            <g key={b.id} className="cursor-pointer" onClick={() => setStep(b.id)}>
              <rect
                x={b.x}
                y={b.y}
                width={b.w}
                height={56}
                rx={6}
                fill={sel ? "#1c1714" : "#100d0b"}
                stroke={sel ? b.col : "#2a231d"}
                strokeWidth={sel ? 2 : 1}
              />
              <text x={b.x + 10} y={b.y + 24} fill="#f4efe8" fontSize="11.5" fontWeight={600}>
                {b.label}
              </text>
              <text x={b.x + 10} y={b.y + 42} fill={b.col} fontSize="9.5" fontFamily="var(--font-d8-mono)">
                {b.sub}
              </text>
            </g>
          );
        })}
      </svg>

      <div className="mt-3 rounded border border-stage-border bg-[#100d0b] p-3 text-xs">
        <div className="font-semibold text-warm-ink">{nodes[step].title}</div>
        <p className="mt-1 text-stone">{nodes[step].detail}</p>
      </div>
    </div>
  );
}
