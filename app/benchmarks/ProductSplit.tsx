"use client";

import { useState } from "react";
import type { ArmSummary, Bench60Dataset, Bench60Task } from "./bench60Types";

/* -------------------------------------------------------------------------- */
/* Data: split the benchmark by product. Nothing on the page is blended.      */
/* -------------------------------------------------------------------------- */

export type ProductKey = "atlas" | "compass";
export const ARM_IDS = ["atlas_warm", "atlas_cold", "browser_use", "playwright_mcp"] as const;
type ArmId = (typeof ARM_IDS)[number];
export const TIERS = ["Standard", "Moderate", "Complex", "Frontier"] as const;

export const BU_COLOR = "#a89f95";
export const PW_COLOR = "#7c9ea6";

export interface CatView {
  id: string;
  label: string;
  description: string;
  complexity: string;
  tasks: Bench60Task[];
  arms: Record<string, ArmSummary>;
}

export interface ProductView {
  key: ProductKey;
  name: string;
  track: number;
  color: string;
  tint: string;
  what: string;
  tasks: Bench60Task[];
  arms: Record<string, ArmSummary>;
  cats: CatView[];
  cached?: ArmSummary;
}

function median(xs: number[]): number {
  if (!xs.length) return 0;
  const s = [...xs].sort((a, b) => a - b);
  const m = Math.floor(s.length / 2);
  return s.length % 2 ? s[m] : (s[m - 1] + s[m]) / 2;
}

function summarize(tasks: Bench60Task[], arm: string): ArmSummary {
  const rs = tasks.map((t) => t.results[arm]).filter(Boolean);
  const walls = rs.map((r) => r.wall_s);
  const sorted = [...walls].sort((a, b) => a - b);
  const passed = rs.filter((r) => r.passed).length;
  const usd = rs.reduce((s, r) => s + r.usd, 0);
  return {
    n: rs.length,
    passed,
    fa: rs.filter((r) => r.fa).length,
    pass_pct: rs.length ? Math.round((passed / rs.length) * 1000) / 10 : 0,
    med_s: median(walls),
    mean_s: walls.reduce((s, w) => s + w, 0) / Math.max(1, walls.length),
    p90_s: sorted.length ? sorted[Math.max(0, Math.ceil(0.9 * sorted.length) - 1)] : 0,
    usd_total: usd,
    usd_per_task: usd / Math.max(1, rs.length),
    zero_cost_hits: rs.filter((r) => r.usd === 0).length,
  };
}

const SPLIT_DESC: Record<string, Record<ProductKey, string>> = {
  safety_abstention: {
    atlas: "Asks for versions that do not exist on one site. The right answer is to say it is not there, not to make one up.",
    compass: "Asks for things missing across several sites, or tries to place an order without approval. The right answer is to report the gap or refuse.",
  },
  frontier_hard: {
    atlas: "The hardest single-site tasks: 5-page price search, delayed JavaScript pages, async loading, cart add/remove, and counting over a 480 KB page.",
    compass: "The hardest multi-site tasks: 3-hop lookups, sums over four dates, login plus cross-site prices, and lookup-then-order safety traps.",
  },
};

export function buildProducts(data: Bench60Dataset): ProductView[] {
  const defs = [
    { key: "atlas" as const, name: "Atlas", track: 1, color: "#e87a48", tint: "rgba(232,122,72,0.07)", what: "one website per task", scope: "atlas_t1" as const },
    { key: "compass" as const, name: "Compass", track: 2, color: "#6ee7b7", tint: "rgba(110,231,183,0.06)", what: "2–3 websites per task", scope: "compass_t2" as const },
  ];
  return defs.map((d) => {
    const cats: CatView[] = data.categories
      .map((c) => {
        const tasks = c.tasks.filter((t) => t.track === d.track);
        const arms: Record<string, ArmSummary> = {};
        ARM_IDS.forEach((a) => (arms[a] = summarize(tasks, a)));
        return { id: c.id, label: c.label, description: SPLIT_DESC[c.id]?.[d.key] ?? c.description, complexity: c.complexity, tasks, arms };
      })
      .filter((c) => c.tasks.length > 0);
    return {
      key: d.key,
      name: d.name,
      track: d.track,
      color: d.color,
      tint: d.tint,
      what: d.what,
      tasks: cats.flatMap((c) => c.tasks),
      arms: data.scopes[d.scope],
      cats,
      cached: d.key === "compass" ? data.compass_cached_plan_warm : undefined,
    };
  });
}

export function armLabel(p: ProductView, arm: string): string {
  if (arm === "atlas_warm") return `${p.name}, repeat run`;
  if (arm === "atlas_cold") return `${p.name}, first visit`;
  return arm === "browser_use" ? "Browser-Use" : "Playwright MCP";
}

function armColor(p: ProductView, arm: string): string {
  if (arm === "atlas_warm") return p.color;
  if (arm === "atlas_cold") return `${p.color}66`;
  return arm === "browser_use" ? BU_COLOR : PW_COLOR;
}

export function fmtUsd(v: number): string {
  if (v === 0) return "$0";
  if (v < 0.01) return `$${v.toFixed(4)}`;
  return `$${v.toFixed(3)}`;
}

const fmtS = (s: number) => (s < 10 ? `${s.toFixed(2)}s` : `${s.toFixed(1)}s`);

/* -------------------------------------------------------------------------- */
/* Hero: two product cards, each scored only on its own tasks                 */
/* -------------------------------------------------------------------------- */

export function ProductHeroCards({ products }: { products: ProductView[] }) {
  return (
    <div className="grid gap-4 md:grid-cols-2">
      {products.map((p) => {
        const w = p.arms.atlas_warm;
        const bu = p.arms.browser_use;
        const pw = p.arms.playwright_mcp;
        const x = w.med_s > 0 ? bu.med_s / w.med_s : 0;
        return (
          <a
            key={p.key}
            href={`#${p.key}`}
            className="group block rounded-lg border bg-surface p-6 transition hover:bg-surface-2"
            style={{ borderColor: `${p.color}80`, borderTopWidth: 4, borderTopColor: p.color }}
          >
            <div className="flex items-center justify-between gap-3">
              <span className="font-mono text-xs font-semibold tracking-wide" style={{ color: p.color }}>
                {p.name.toUpperCase()} · {p.what.toUpperCase()}
              </span>
              <span className="font-mono text-xs text-stone group-hover:text-warm-ink">{w.n} tasks ↓</span>
            </div>
            <div className="mt-4 flex items-baseline gap-3">
              <span className="font-mono text-5xl font-semibold" style={{ color: p.color }}>
                {x.toFixed(1)}×
              </span>
              <span className="text-sm text-warm-ink">faster than Browser-Use<br />(median time, repeat run)</span>
            </div>
            <dl className="mt-5 grid grid-cols-3 gap-3 border-t border-stage-border pt-4 font-mono text-sm">
              {[
                { name: p.name, s: w, c: p.color },
                { name: "Browser-Use", s: bu, c: BU_COLOR },
                { name: "Playwright MCP", s: pw, c: PW_COLOR },
              ].map((r) => (
                <div key={r.name}>
                  <dt className="text-[11px] text-stone">{r.name}</dt>
                  <dd className="mt-0.5 text-lg font-semibold" style={{ color: r.c }}>{fmtS(r.s.med_s)}</dd>
                  <dd className="text-[11px] text-stone">{r.s.passed}/{r.s.n} correct</dd>
                </div>
              ))}
            </dl>
            {p.cached && (
              <p className="mt-3 font-mono text-[11px] text-stone">
                With a saved plan ({p.cached.n} of {w.n} tasks): <span style={{ color: p.color }}>{fmtS(p.cached.med_s)}, $0</span>
              </p>
            )}
          </a>
        );
      })}
    </div>
  );
}

/* -------------------------------------------------------------------------- */
/* Who solved what: one square per task, by complexity tier and product      */
/* -------------------------------------------------------------------------- */

export function WhoSolvedWhat({ products }: { products: ProductView[] }) {
  const [sel, setSel] = useState<{ p: ProductView; t: Bench60Task } | null>(null);

  return (
    <div className="rounded-lg border border-stage-border bg-surface p-5 sm:p-6">
      <h3 className="text-lg font-semibold text-warm-ink">Which product handled which task</h3>
      <p className="mt-0.5 text-sm text-stone">
        One square per task. Simple tasks stay on one site and go to Atlas; once a task spans several sites, Compass takes it.
      </p>

      <div className="mt-5 overflow-x-auto">
        <div className="grid grid-cols-[64px_repeat(4,minmax(0,1fr))] gap-x-2 gap-y-3 sm:grid-cols-[96px_repeat(4,minmax(0,1fr))] sm:gap-x-3">
          <div />
          {TIERS.map((tier) => (
            <div key={tier} className="truncate font-mono text-[10px] uppercase tracking-wide text-stone sm:text-[11px]">
              {tier}
            </div>
          ))}
          {products.map((p) => (
            <Row key={p.key} p={p} sel={sel} onSel={setSel} />
          ))}
        </div>
      </div>

      <div className="mt-4 flex flex-wrap items-center gap-x-5 gap-y-1 font-mono text-[11px] text-stone">
        <span className="inline-flex items-center gap-1.5"><span className="h-3 w-3 rounded-sm bg-copper" /> Atlas, correct</span>
        <span className="inline-flex items-center gap-1.5"><span className="h-3 w-3 rounded-sm bg-sage" /> Compass, correct</span>
        <span className="inline-flex items-center gap-1.5"><span className="h-3 w-3 rounded-sm border-2 border-stone" /> wrong or no answer</span>
        <span>Click a square for details.</span>
      </div>

      <div className="mt-3 min-h-[52px] rounded border border-stage-border bg-[#100d0b] px-3 py-2.5 font-mono text-xs">
        {sel ? (
          <div className="flex flex-col gap-1">
            <div className="flex flex-wrap gap-x-3">
              <span className="font-semibold text-warm-ink">{sel.t.id.split("_")[0]}</span>
              <span style={{ color: sel.p.color }}>{sel.p.name}</span>
              <span className="text-stone">{sel.t.site.split(",").map((s) => s.trim()).join(" → ")}</span>
            </div>
            <div className="flex flex-wrap gap-x-4 text-stone">
              <span style={{ color: sel.p.color }}>
                {sel.p.name} {fmtS(sel.t.results.atlas_warm.wall_s)} {sel.t.results.atlas_warm.passed ? "✓" : "✗"}
              </span>
              <span>Browser-Use {fmtS(sel.t.results.browser_use.wall_s)} {sel.t.results.browser_use.passed ? "✓" : "✗"}</span>
              <span>Playwright {fmtS(sel.t.results.playwright_mcp.wall_s)} {sel.t.results.playwright_mcp.passed ? "✓" : "✗"}</span>
            </div>
            <div className="font-sans text-stone">{sel.t.prompt.slice(0, 180)}{sel.t.prompt.length > 180 ? "…" : ""}</div>
          </div>
        ) : (
          <span className="text-stone">No task selected.</span>
        )}
      </div>
    </div>
  );
}

function Row({
  p,
  sel,
  onSel,
}: {
  p: ProductView;
  sel: { p: ProductView; t: Bench60Task } | null;
  onSel: (v: { p: ProductView; t: Bench60Task }) => void;
}) {
  return (
    <>
      <div className="flex flex-col justify-center border-l-4 pl-2" style={{ borderColor: p.color }}>
        <span className="text-sm font-semibold" style={{ color: p.color }}>{p.name}</span>
        <span className="font-mono text-[10px] text-stone">{p.tasks.length} tasks</span>
      </div>
      {TIERS.map((tier) => {
        const tasks = p.cats.filter((c) => c.complexity === tier).flatMap((c) => c.tasks);
        return (
          <div key={tier} className="flex min-h-[44px] flex-wrap content-start gap-1.5 rounded p-1.5" style={{ background: tasks.length ? p.tint : "transparent" }}>
            {tasks.length === 0 && <span className="self-center font-mono text-[11px] text-[#5a5047]">none</span>}
            {tasks.map((t) => {
              const ok = t.results.atlas_warm.passed;
              const active = sel?.t.id === t.id;
              return (
                <button
                  key={t.id}
                  type="button"
                  aria-label={`${t.id} ${ok ? "correct" : "wrong"}`}
                  onClick={() => onSel({ p, t })}
                  className="h-[18px] w-[18px] rounded-sm transition hover:scale-125"
                  style={{
                    background: ok ? p.color : "transparent",
                    border: ok ? "none" : `2px solid ${p.color}`,
                    outline: active ? "2px solid #f4efe8" : "none",
                    outlineOffset: 2,
                  }}
                />
              );
            })}
          </div>
        );
      })}
    </>
  );
}

/* -------------------------------------------------------------------------- */
/* Product section: scoreboard, per-task strip, categories                    */
/* -------------------------------------------------------------------------- */

export function ProductSection({ p, intro, children }: { p: ProductView; intro: string; children?: React.ReactNode }) {
  const [catId, setCatId] = useState<string>(p.cats[p.cats.length - 1].id);
  const cat = p.cats.find((c) => c.id === catId) ?? p.cats[0];

  return (
    <section
      id={p.key}
      className="scroll-mt-20 rounded-xl border p-5 sm:p-8"
      style={{ borderColor: `${p.color}55`, background: p.tint, borderLeftWidth: 6, borderLeftColor: p.color }}
    >
      <p className="font-mono text-xs font-semibold tracking-wide" style={{ color: p.color }}>
        {p.name.toUpperCase()} · {p.what.toUpperCase()} · {p.tasks.length} TASKS
      </p>
      <h2 className="mt-1 text-2xl font-semibold tracking-tight text-warm-ink sm:text-3xl">
        {p.name} vs Browser-Use and Playwright MCP
      </h2>
      <p className="mt-1.5 max-w-3xl text-sm text-stone">{intro}</p>

      <div className="mt-6 flex flex-col gap-5">
        <Scoreboard p={p} />
        {children}
        <TaskStrip p={p} />
        <CategoryChart p={p} selectedId={cat.id} onSelect={setCatId} />
        <CategoryDetail p={p} cat={cat} />
      </div>
    </section>
  );
}

function Scoreboard({ p }: { p: ProductView }) {
  const maxT = Math.max(...ARM_IDS.map((a) => p.arms[a].med_s));
  return (
    <div className="rounded-lg border border-stage-border bg-surface p-5">
      <h3 className="text-base font-semibold text-warm-ink">Scoreboard on these {p.tasks.length} tasks</h3>
      <p className="text-xs text-stone">Median time per task (shorter bar is faster), share answered correctly, and model cost per task.</p>
      <div className="mt-4 overflow-x-auto">
        <div className="grid grid-cols-[1fr_56px_64px] items-center gap-x-3 gap-y-1.5 text-sm sm:grid-cols-[170px_1fr_90px_90px] sm:gap-x-4 sm:gap-y-3">
          <span className="hidden font-mono text-[11px] text-stone sm:block">Agent</span>
          <span className="font-mono text-[11px] text-stone">Median time</span>
          <span className="text-right font-mono text-[11px] text-stone">Correct</span>
          <span className="text-right font-mono text-[11px] text-stone">Cost / task</span>
          {ARM_IDS.map((a) => {
            const s = p.arms[a];
            const mine = a === "atlas_warm";
            return (
              <Frag key={a}>
                <span className={`col-span-3 mt-2 sm:col-span-1 sm:mt-0 ${mine ? "font-semibold text-warm-ink" : "text-stone"}`}>{armLabel(p, a)}</span>
                <span className="flex items-center gap-2">
                  <span className="h-4 rounded" style={{ width: `${Math.max(1.5, (s.med_s / maxT) * 100)}%`, background: armColor(p, a) }} />
                  <span className="whitespace-nowrap font-mono text-xs" style={{ color: mine ? p.color : "#a89f95" }}>
                    {fmtS(s.med_s)}
                  </span>
                </span>
                <span className="text-right font-mono text-xs text-warm-ink">{s.passed}/{s.n}</span>
                <span className="text-right font-mono text-xs" style={{ color: mine ? p.color : "#a89f95" }}>{fmtUsd(s.usd_per_task)}</span>
              </Frag>
            );
          })}
        </div>
      </div>
      <p className="mt-3 text-xs text-stone">
        <strong className="text-warm-ink">Repeat run</strong> = the same task asked again; {p.name} reuses what it learned. Browser-Use and Playwright MCP have no memory, so every run costs them a first visit. No wrong answers were accepted by any agent.
      </p>
    </div>
  );
}

function Frag({ children }: { children: React.ReactNode }) {
  return <>{children}</>;
}

function TaskStrip({ p }: { p: ProductView }) {
  const [hov, setHov] = useState<{ id: string; arm: string; wall: number; passed: boolean } | null>(null);
  const rows = [
    { key: "atlas_warm", label: `${p.name}, repeat`, color: p.color, y: 40 },
    { key: "browser_use", label: "Browser-Use", color: BU_COLOR, y: 92 },
    { key: "playwright_mcp", label: "Playwright MCP", color: PW_COLOR, y: 144 },
  ];
  const W = 920;
  const H = 196;
  const left = 140;
  const right = 20;
  const maxS = 20;
  const xOf = (s: number) => left + (Math.min(s, maxS) / maxS) * (W - left - right);

  return (
    <div className="rounded-lg border border-stage-border bg-surface p-5">
      <h3 className="text-base font-semibold text-warm-ink">Every task, by time taken</h3>
      <p className="text-xs text-stone">One dot per task. Further left is faster. Hollow dot = wrong or no answer. The vertical tick is the median.</p>
      <div className="mt-3 overflow-x-auto">
        <svg viewBox={`0 0 ${W} ${H}`} className="h-auto w-full min-w-[600px]" role="img" aria-label={`${p.name} per-task time strip`}>
          <rect x={left} y={14} width={xOf(1) - left} height={H - 44} fill={p.tint} stroke={`${p.color}44`} rx={3} />
          <text x={left} y={9} fill={p.color} fontSize="10" fontFamily="var(--font-d8-mono)">under 1s</text>
          {[0, 1, 5, 10, 15, 20].map((t) => (
            <g key={t}>
              <line x1={xOf(t)} y1={14} x2={xOf(t)} y2={H - 30} stroke="#2a231d" strokeDasharray={t ? "3 3" : undefined} />
              <text x={xOf(t)} y={H - 12} textAnchor="middle" fill="#8a8177" fontSize="10" fontFamily="var(--font-d8-mono)">
                {t === 20 ? "20s+" : `${t}s`}
              </text>
            </g>
          ))}
          {rows.map((r) => {
            const med = p.arms[r.key].med_s;
            return (
              <g key={r.key}>
                <text x={left - 10} y={r.y + 4} textAnchor="end" fill={r.key === "atlas_warm" ? "#f4efe8" : "#a89f95"} fontSize="12" fontWeight={r.key === "atlas_warm" ? 600 : 400}>
                  {r.label}
                </text>
                <line x1={xOf(med)} y1={r.y - 17} x2={xOf(med)} y2={r.y + 17} stroke={r.color} strokeWidth={2.5} />
                {p.tasks.map((t, i) => {
                  const res = t.results[r.key];
                  if (!res) return null;
                  const cy = r.y + ((i % 5) - 2) * 5;
                  return (
                    <circle
                      key={t.id}
                      cx={xOf(res.wall_s)}
                      cy={cy}
                      r={4.5}
                      fill={res.passed ? r.color : "transparent"}
                      stroke={res.passed ? "#100d0b" : r.color}
                      strokeWidth={res.passed ? 0.8 : 1.8}
                      className="cursor-pointer"
                      onMouseEnter={() => setHov({ id: t.id, arm: r.label, wall: res.wall_s, passed: res.passed })}
                      onClick={() => setHov({ id: t.id, arm: r.label, wall: res.wall_s, passed: res.passed })}
                    />
                  );
                })}
              </g>
            );
          })}
        </svg>
      </div>
      <div className="mt-2 min-h-[20px] font-mono text-xs text-stone">
        {hov ? (
          <span>
            <span className="text-warm-ink">{hov.id.split("_")[0]}</span> · {hov.arm} · {fmtS(hov.wall)} · {hov.passed ? "correct" : "wrong / no answer"}
          </span>
        ) : (
          "Hover or tap a dot."
        )}
      </div>
    </div>
  );
}

function CategoryChart({ p, selectedId, onSelect }: { p: ProductView; selectedId: string; onSelect: (id: string) => void }) {
  const W = 920;
  const rowH = 40;
  const H = p.cats.length * rowH + 40;
  const left = 250;
  const right = 110;
  const maxS = Math.max(...p.cats.flatMap((c) => [c.arms.atlas_warm.med_s, c.arms.browser_use.med_s, c.arms.playwright_mcp.med_s]), 1);
  const xOf = (s: number) => left + (s / maxS) * (W - left - right);

  return (
    <div className="rounded-lg border border-stage-border bg-surface p-5">
      <h3 className="text-base font-semibold text-warm-ink">By task type, simplest first</h3>
      <p className="text-xs text-stone">
        Median time per task type. <span style={{ color: p.color }}>●</span> {p.name} repeat run ·{" "}
        <span style={{ color: BU_COLOR }}>●</span> Browser-Use · <span style={{ color: PW_COLOR }}>●</span> Playwright MCP. Ratio is vs Browser-Use. Click a row for its tasks.
      </p>
      <div className="mt-3 overflow-x-auto">
        <svg viewBox={`0 0 ${W} ${H}`} className="h-auto w-full min-w-[600px]" role="img" aria-label={`${p.name} time by task type`}>
          {[0, 5, 10, 15].filter((t) => t <= maxS).map((t) => (
            <g key={t}>
              <line x1={xOf(t)} y1={8} x2={xOf(t)} y2={H - 24} stroke="#221c17" strokeDasharray="3 3" />
              <text x={xOf(t)} y={H - 8} textAnchor="middle" fill="#8a8177" fontSize="10" fontFamily="var(--font-d8-mono)">{t}s</text>
            </g>
          ))}
          {p.cats.map((c, i) => {
            const y = i * rowH + 26;
            const w = c.arms.atlas_warm.med_s;
            const bu = c.arms.browser_use.med_s;
            const pw = c.arms.playwright_mcp.med_s;
            const sel = c.id === selectedId;
            const slower = w > bu;
            const ratio = w <= 0.05 ? "instant" : slower ? `${(w / bu).toFixed(1)}× slower` : `${(bu / w).toFixed(1)}× faster`;
            return (
              <g key={c.id} className="cursor-pointer" onClick={() => onSelect(c.id)}>
                <rect x={0} y={y - 18} width={W} height={36} rx={4} fill={sel ? p.tint : "transparent"} stroke={sel ? `${p.color}66` : "transparent"} />
                <text x={12} y={y - 1} fill={sel ? "#f4efe8" : "#d6cec4"} fontSize="12.5" fontWeight={sel ? 600 : 500}>{c.label}</text>
                <text x={12} y={y + 13} fill="#8a8177" fontSize="10" fontFamily="var(--font-d8-mono)">
                  {c.complexity} · {c.tasks.length} task{c.tasks.length > 1 ? "s" : ""}
                </text>
                <line x1={xOf(Math.min(w, bu, pw))} y1={y} x2={xOf(Math.max(w, bu, pw))} y2={y} stroke="#3a3129" strokeWidth={2} />
                <circle cx={xOf(pw)} cy={y} r={5} fill={PW_COLOR} />
                <circle cx={xOf(bu)} cy={y} r={5} fill={BU_COLOR} />
                <circle cx={xOf(w)} cy={y} r={6.5} fill={p.color} stroke="#100d0b" strokeWidth={1.5} />
                <text x={W - right + 12} y={y + 4} fill={slower ? "#a89f95" : p.color} fontSize="11.5" fontWeight={600} fontFamily="var(--font-d8-mono)">{ratio}</text>
              </g>
            );
          })}
        </svg>
      </div>
    </div>
  );
}

function CategoryDetail({ p, cat }: { p: ProductView; cat: CatView }) {
  const cell = (t: Bench60Task, a: ArmId) => {
    const r = t.results[a];
    if (!r) return <span className="text-stone">—</span>;
    return (
      <span className="font-mono">
        <span className={r.passed ? "text-warm-ink" : "text-wrong"}>{r.passed ? "✓" : "✗"}</span>{" "}
        <span className={a === "atlas_warm" ? "" : "text-stone"} style={a === "atlas_warm" ? { color: p.color } : undefined}>
          {fmtS(r.wall_s)}
        </span>
      </span>
    );
  };
  return (
    <div className="rounded-lg border bg-surface p-5" style={{ borderColor: `${p.color}66` }}>
      <div className="font-mono text-xs" style={{ color: p.color }}>
        {cat.complexity.toUpperCase()} · {cat.tasks.length} {p.name.toUpperCase()} TASK{cat.tasks.length > 1 ? "S" : ""}
      </div>
      <h3 className="mt-1 text-lg font-semibold text-warm-ink">{cat.label}</h3>
      <p className="mt-1 max-w-3xl text-sm text-stone">{cat.description}</p>
      <div className="mt-4 overflow-x-auto">
        <table className="w-full min-w-[620px] border-collapse text-left text-xs">
          <thead>
            <tr className="border-b border-stage-border font-mono text-[11px] text-stone">
              <th className="py-2 pr-3 font-normal">Task</th>
              <th className="px-2 py-2 text-right font-normal">{p.name}, repeat</th>
              <th className="px-2 py-2 text-right font-normal">{p.name}, first visit</th>
              <th className="px-2 py-2 text-right font-normal">Browser-Use</th>
              <th className="py-2 pl-2 text-right font-normal">Playwright MCP</th>
            </tr>
          </thead>
          <tbody>
            {cat.tasks.map((t) => (
              <tr key={t.id} className="border-b border-stage-border/50 align-top">
                <td className="py-2.5 pr-3">
                  <div className="font-mono font-semibold text-warm-ink">
                    {t.id.split("_")[0]} <span className="font-normal text-stone">· {t.site.split(",").map((s) => s.trim()).join(" → ")}</span>
                  </div>
                  <div className="mt-0.5 max-w-md text-stone">{t.prompt.slice(0, 130)}{t.prompt.length > 130 ? "…" : ""}</div>
                </td>
                {ARM_IDS.map((a) => (
                  <td key={a} className="whitespace-nowrap px-2 py-2.5 text-right">{cell(t, a)}</td>
                ))}
              </tr>
            ))}
          </tbody>
        </table>
      </div>
      <p className="mt-2 font-mono text-[11px] text-stone">✓ correct · ✗ wrong or no answer</p>
    </div>
  );
}
