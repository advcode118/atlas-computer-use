"use client";

import { useState } from "react";
import type { Bench60Category, Bench60Dataset } from "./bench60Types";

/* -------------------------------------------------------------------------- */
/* 1. All-60 Tasks Latency Strip / Beeswarm (Warm vs Browser-Use vs Playwright)*/
/* -------------------------------------------------------------------------- */
export function LatencyBeeswarm({ data }: { data: Bench60Dataset }) {
  const [hovered, setHovered] = useState<{
    id: string;
    arm: string;
    wall: number;
    usd: number;
    passed: boolean;
    x: number;
    y: number;
  } | null>(null);

  const allTasks = data.categories.flatMap((c) => c.tasks);
  const rows: { key: string; label: string; color: string; y: number }[] = [
    { key: "atlas_warm", label: "Atlas + Compass (warm)", color: "#e87a48", y: 42 },
    { key: "browser_use", label: "Browser-Use (cold)", color: "#a89f95", y: 98 },
    { key: "playwright_mcp", label: "Playwright MCP (cold)", color: "#7c9ea6", y: 154 },
  ];

  const W = 920;
  const H = 204;
  const left = 185;
  const right = 24;
  const plotW = W - left - right;
  const maxS = 25;
  const xOf = (s: number) => left + (Math.min(s, maxS) / maxS) * plotW;
  const ticks = [0, 1, 5, 10, 15, 20, 25];

  return (
    <div className="rounded-lg border border-stage-border bg-surface p-5 sm:p-6">
      <div className="flex flex-wrap items-end justify-between gap-3">
        <div>
          <h3 className="text-lg font-semibold text-warm-ink">Every task, plotted by wall time (60 tasks)</h3>
          <p className="mt-0.5 text-xs text-stone">
            Each dot is one live task. Hover any dot to inspect exact latency and cost. Values &gt;25s are pinned at 25s+.
          </p>
        </div>
        <div className="flex items-center gap-4 font-mono text-[11px] text-stone">
          <span className="inline-flex items-center gap-1.5">
            <span className="h-2.5 w-2.5 rounded-full bg-copper" /> Warm reuse
          </span>
          <span className="inline-flex items-center gap-1.5">
            <span className="h-2.5 w-2.5 rounded-full bg-stone" /> Browser-Use
          </span>
          <span className="inline-flex items-center gap-1.5">
            <span className="h-2.5 w-2.5 rounded-full bg-[#7c9ea6]" /> Playwright MCP
          </span>
        </div>
      </div>

      <div className="relative mt-4 overflow-x-auto">
        <svg viewBox={`0 0 ${W} ${H}`} className="h-auto w-full min-w-[640px]" role="img" aria-label="60-task latency beeswarm">
          {/* Sub-1s highlight zone */}
          <rect x={left} y={14} width={xOf(1) - left} height={H - 42} fill="rgba(232, 122, 72, 0.08)" rx={4} />
          <text x={left + 4} y={24} fill="#e87a48" fontSize="9.5" fontFamily="var(--font-d8-mono)">&lt;1s zone</text>

          {/* Grid lines */}
          {ticks.map((t) => (
            <g key={t}>
              <line x1={xOf(t)} y1={14} x2={xOf(t)} y2={H - 28} stroke="#2a231d" strokeDasharray={t === 0 ? undefined : "3 3"} />
              <text x={xOf(t)} y={H - 10} textAnchor="middle" fill="#8a8177" fontSize="10" fontFamily="var(--font-d8-mono)">
                {t === 25 ? "25s+" : `${t}s`}
              </text>
            </g>
          ))}

          {/* Rows & dots */}
          {rows.map((row) => {
            const med = data.scopes.all[row.key]?.med_s ?? 0;
            return (
              <g key={row.key}>
                <text x={left - 12} y={row.y + 4} textAnchor="end" fill={row.key === "atlas_warm" ? "#f4efe8" : "#a89f95"} fontSize="11.5" fontWeight={row.key === "atlas_warm" ? 600 : 400}>
                  {row.label}
                </text>
                <line x1={left} y1={row.y} x2={W - right} y2={row.y} stroke="#221c17" />
                {/* Median marker */}
                <line x1={xOf(med)} y1={row.y - 16} x2={xOf(med)} y2={row.y + 16} stroke={row.color} strokeWidth={2} />
                {allTasks.map((task, idx) => {
                  const res = task.results[row.key];
                  if (!res) return null;
                  const jitter = ((idx % 5) - 2) * 4.5;
                  const cx = xOf(res.wall_s);
                  const cy = row.y + jitter;
                  return (
                    <circle
                      key={`${row.key}-${task.id}`}
                      cx={cx}
                      cy={cy}
                      r={res.passed ? 4.2 : 3.5}
                      fill={res.passed ? row.color : "transparent"}
                      stroke={res.passed ? "#100d0b" : "#df7171"}
                      strokeWidth={res.passed ? 0.8 : 1.5}
                      opacity={0.9}
                      className="cursor-pointer transition-opacity hover:opacity-100"
                      onMouseEnter={() =>
                        setHovered({
                          id: task.id,
                          arm: row.label,
                          wall: res.wall_s,
                          usd: res.usd,
                          passed: res.passed,
                          x: cx,
                          y: cy,
                        })
                      }
                      onMouseLeave={() => setHovered(null)}
                    />
                  );
                })}
              </g>
            );
          })}
        </svg>

        {hovered && (
          <div className="mt-2 flex flex-wrap items-center justify-between gap-2 rounded border border-copper/40 bg-[#100d0b] px-3 py-2 font-mono text-xs">
            <span className="font-semibold text-warm-ink">{hovered.id}</span>
            <span className="text-stone">{hovered.arm}</span>
            <span className="text-copper">{hovered.wall.toFixed(2)}s</span>
            <span className="text-stone">{hovered.usd === 0 ? "$0.00" : `$${hovered.usd.toFixed(4)}`}</span>
            <span className={hovered.passed ? "text-sage" : "text-wrong"}>{hovered.passed ? "PASS" : "FAIL"}</span>
          </div>
        )}
      </div>
    </div>
  );
}

/* -------------------------------------------------------------------------- */
/* 2. Speed × Cost Pareto Frontier SVG                                        */
/* -------------------------------------------------------------------------- */
export function ParetoFrontier({ data }: { data: Bench60Dataset }) {
  const [activeId, setActiveId] = useState<string>("atlas_t1_warm");

  const points = [
    {
      id: "compass_cached",
      label: "Compass (cached plan)",
      time: data.compass_cached_plan_warm.med_s,
      cost: 0,
      acc: 100,
      color: "#6ee7b7",
      note: "9 multi-site tasks that hit a saved Compass plan: 0.36s median, 0 LLM calls, $0.0000.",
    },
    {
      id: "atlas_t1_warm",
      label: "Atlas Direct (warm, 40)",
      time: data.scopes.atlas_t1.atlas_warm.med_s,
      cost: data.scopes.atlas_t1.atlas_warm.usd_per_task,
      acc: data.scopes.atlas_t1.atlas_warm.pass_pct,
      color: "#e87a48",
      note: "Single-site compiled HTTP & cached DOM replay: 0.47s median, 39/40 pass (0 FA), 35/40 at $0.00.",
    },
    {
      id: "all_warm",
      label: "All-60 Combined (warm)",
      time: data.scopes.all.atlas_warm.med_s,
      cost: data.scopes.all.atlas_warm.usd_per_task,
      acc: data.scopes.all.atlas_warm.pass_pct,
      color: "#f4b08e",
      note: "Full 60-task combined warm median: 0.81s, 58/60 pass (96.7%, 0 FA), 8.0× faster than Browser-Use.",
    },
    {
      id: "browser_use",
      label: "Browser-Use (cold, 60)",
      time: data.scopes.all.browser_use.med_s,
      cost: data.scopes.all.browser_use.usd_per_task,
      acc: data.scopes.all.browser_use.pass_pct,
      color: "#a89f95",
      note: "Stateless browser agent: 6.47s median, $0.0076/task on every repeat, 0/2 on commit safety gates.",
    },
    {
      id: "playwright_mcp",
      label: "Playwright MCP (cold, 60)",
      time: data.scopes.all.playwright_mcp.med_s,
      cost: data.scopes.all.playwright_mcp.usd_per_task,
      acc: data.scopes.all.playwright_mcp.pass_pct,
      color: "#7c9ea6",
      note: "Stateless MCP browser loop: 7.73s median, $0.0171/task on every repeat, 0/2 on commit safety gates.",
    },
    {
      id: "all_cold",
      label: "Atlas + Compass (cold, 60)",
      time: data.scopes.all.atlas_cold.med_s,
      cost: data.scopes.all.atlas_cold.usd_per_task,
      acc: data.scopes.all.atlas_cold.pass_pct,
      color: "#5a5047",
      note: "First-visit investment: maps the site, writes & verifies the script once so every future run is <1s.",
    },
  ];

  const W = 540;
  const H = 290;
  const padL = 62;
  const padR = 24;
  const padT = 22;
  const padB = 42;
  const plotW = W - padL - padR;
  const plotH = H - padT - padB;
  const maxX = 14;
  const maxY = 0.038;
  const xOf = (s: number) => padL + (Math.min(s, maxX) / maxX) * plotW;
  const yOf = (c: number) => padT + plotH - (Math.min(c, maxY) / maxY) * plotH;

  const active = points.find((p) => p.id === activeId) ?? points[1];

  return (
    <div className="rounded-lg border border-stage-border bg-surface p-5 sm:p-6">
      <h3 className="text-lg font-semibold text-warm-ink">Speed × Cost Pareto frontier</h3>
      <p className="mt-0.5 text-xs text-stone">
        Bottom-left is optimal (fastest + cheapest). Click any point to inspect.
      </p>

      <svg viewBox={`0 0 ${W} ${H}`} className="mt-3 h-auto w-full" role="img" aria-label="Speed vs Cost Pareto chart">
        {/* Optimal corner glow box */}
        <rect
          x={padL}
          y={yOf(0.011)}
          width={xOf(2.2) - padL}
          height={yOf(0) - yOf(0.011)}
          fill="rgba(110, 231, 183, 0.07)"
          stroke="rgba(110, 231, 183, 0.25)"
          strokeDasharray="3 3"
          rx={4}
        />
        <text x={padL + 6} y={yOf(0.0128)} fill="#6ee7b7" fontSize="9.5" fontFamily="var(--font-d8-mono)">
          OPTIMAL (FAST + ~FREE)
        </text>

        {/* Axes */}
        <line x1={padL} y1={padT} x2={padL} y2={H - padB} stroke="#362e27" />
        <line x1={padL} y1={H - padB} x2={W - padR} y2={H - padB} stroke="#362e27" />

        {[0, 3, 6, 9, 12].map((t) => (
          <g key={t}>
            <line x1={xOf(t)} y1={padT} x2={xOf(t)} y2={H - padB} stroke="#221c17" strokeDasharray="2 3" />
            <text x={xOf(t)} y={H - padB + 16} textAnchor="middle" fill="#8a8177" fontSize="10" fontFamily="var(--font-d8-mono)">
              {t}s
            </text>
          </g>
        ))}
        {[0, 0.01, 0.02, 0.03].map((c) => (
          <g key={c}>
            <line x1={padL} y1={yOf(c)} x2={W - padR} y2={yOf(c)} stroke="#221c17" strokeDasharray="2 3" />
            <text x={padL - 8} y={yOf(c) + 3} textAnchor="end" fill="#8a8177" fontSize="10" fontFamily="var(--font-d8-mono)">
              ${c.toFixed(2)}
            </text>
          </g>
        ))}

        <text x={padL + plotW / 2} y={H - 6} textAnchor="middle" fill="#a89f95" fontSize="10" fontFamily="var(--font-d8-mono)">
          Median Wall Time (seconds) →
        </text>

        {/* Cold -> Warm arrow */}
        <line
          x1={xOf(data.scopes.all.atlas_cold.med_s)}
          y1={yOf(data.scopes.all.atlas_cold.usd_per_task)}
          x2={xOf(data.scopes.all.atlas_warm.med_s) + 10}
          y2={yOf(data.scopes.all.atlas_warm.usd_per_task) - 6}
          stroke="#e87a48"
          strokeWidth={1.5}
          strokeDasharray="4 3"
          opacity={0.7}
        />

        {points.map((pt) => {
          const cx = xOf(pt.time);
          const cy = yOf(pt.cost);
          const sel = pt.id === active.id;
          return (
            <g key={pt.id} className="cursor-pointer" onClick={() => setActiveId(pt.id)}>
              {sel && <circle cx={cx} cy={cy} r={13} fill="none" stroke={pt.color} strokeWidth={1.5} opacity={0.6} />}
              <circle cx={cx} cy={cy} r={7.5} fill={pt.color} stroke="#100d0b" strokeWidth={1.5} />
            </g>
          );
        })}
      </svg>

      <div className="mt-3 rounded border border-stage-border bg-[#100d0b] p-3 text-xs">
        <div className="flex flex-wrap items-center justify-between gap-2 font-mono">
          <span className="font-semibold text-warm-ink">{active.label}</span>
          <span className="text-copper">{active.time.toFixed(2)}s · ${active.cost.toFixed(4)}/task · {active.acc}%</span>
        </div>
        <p className="mt-1 text-stone">{active.note}</p>
      </div>
    </div>
  );
}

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
    { id: "map", x: 14, y: 42, w: 112, label: "1. Automap", sub: "robots + DOM", col: "#7c9ea6" },
    { id: "write", x: 148, y: 42, w: 124, label: "2. Guard + Verify", sub: "0 false accepts", col: "#6ee7b7" },
    { id: "compile", x: 294, y: 42, w: 124, label: "3. Warm Replay", sub: "0.38s · $0.00", col: "#e87a48" },
    { id: "compass", x: 148, y: 152, w: 270, label: "4. Compass Multi-Site + Safety Gates", sub: "parallel leaves · math · 0.36s cached", col: "#f4b08e" },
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

/* -------------------------------------------------------------------------- */
/* 4. 9-Category Speedup Dumbbell Chart (Warm vs Browser-Use)                 */
/* -------------------------------------------------------------------------- */
export function CategoryDumbbell({
  categories,
  selectedId,
  onSelect,
}: {
  categories: Bench60Category[];
  selectedId: string;
  onSelect: (id: string) => void;
}) {
  const W = 920;
  const rowH = 32;
  const H = categories.length * rowH + 34;
  const left = 215;
  const right = 95;
  const plotW = W - left - right;
  const maxS = Math.max(...categories.map((c) => Math.max(c.arms.browser_use.med_s, c.arms.atlas_warm.med_s)), 12);
  const xOf = (s: number) => left + (s / maxS) * plotW;

  return (
    <div className="rounded-lg border border-stage-border bg-surface p-5">
      <div className="flex flex-wrap items-center justify-between gap-2">
        <div>
          <h3 className="text-base font-semibold text-warm-ink">Speedup across all 9 complexity tiers</h3>
          <p className="text-xs text-stone">
            Orange = Atlas/Compass Warm median · Stone = Browser-Use median. Click any row to inspect that category below.
          </p>
        </div>
        <span className="font-mono text-[11px] text-copper">← faster</span>
      </div>

      <div className="mt-3 overflow-x-auto">
        <svg viewBox={`0 0 ${W} ${H}`} className="h-auto w-full min-w-[620px]" role="img" aria-label="Category speedup dumbbell chart">
          {categories.map((cat, idx) => {
            const y = idx * rowH + 22;
            const wS = cat.arms.atlas_warm.med_s;
            const bS = cat.arms.browser_use.med_s;
            const ratio = wS > 0 ? `${(bS / wS).toFixed(1)}×` : "∞";
            const sel = cat.id === selectedId;
            return (
              <g key={cat.id} className="cursor-pointer" onClick={() => onSelect(cat.id)}>
                {sel && <rect x={0} y={y - 14} width={W} height={28} fill="rgba(232, 122, 72, 0.08)" rx={4} />}
                <text x={left - 12} y={y + 4} textAnchor="end" fill={sel ? "#f4efe8" : "#a89f95"} fontSize="11.5" fontWeight={sel ? 600 : 400}>
                  {cat.label}
                </text>
                <line x1={left} y1={y} x2={W - right} y2={y} stroke="#1f1915" />
                <line x1={xOf(wS)} y1={y} x2={xOf(bS)} y2={y} stroke="#e87a48" strokeWidth={2.5} opacity={0.75} />
                <circle cx={xOf(wS)} cy={y} r={5} fill="#e87a48" />
                <circle cx={xOf(bS)} cy={y} r={4.5} fill="#a89f95" />
                <text x={W - right + 10} y={y + 4} fill="#e87a48" fontSize="11" fontFamily="var(--font-d8-mono)" fontWeight={600}>
                  {ratio} faster
                </text>
              </g>
            );
          })}
        </svg>
      </div>
    </div>
  );
}
