"use client";

import { useRef, useState } from "react";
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
  if (arm === "atlas_cold") return `${p.color}59`;
  return arm === "browser_use" ? BU_COLOR : PW_COLOR;
}

export function fmtUsd(v: number): string {
  if (v === 0) return "$0";
  if (v < 0.01) return `$${v.toFixed(4)}`;
  return `$${v.toFixed(3)}`;
}

const fmtK = (perTask: number) => (perTask === 0 ? "$0" : `$${(perTask * 1000).toFixed(1)}`);
const fmtS = (s: number) => (s < 0.005 ? "<0.01s" : s < 10 ? `${s.toFixed(2)}s` : `${s.toFixed(1)}s`);
const shortId = (id: string) => id.split("_")[0];
const sites = (t: Bench60Task) => t.site.split(",").map((s) => s.trim()).join(" → ");

/* -------------------------------------------------------------------------- */
/* Hero card = the one scoreboard per product                                 */
/* -------------------------------------------------------------------------- */

export function ProductHeroCards({ products }: { products: ProductView[] }) {
  return (
    <div className="grid items-start gap-4 lg:grid-cols-2">
      {products.map((p) => (
        <ProductCard key={p.key} p={p} />
      ))}
    </div>
  );
}

function payback(cold: number, warm: number, base: number): number | null {
  for (let k = 1; k <= 50; k++) if (cold + (k - 1) * warm <= k * base) return k;
  return null;
}

const ordinal = (k: number) => `${k}${k === 1 ? "st" : k === 2 ? "nd" : k === 3 ? "rd" : "th"}`;

const MISS_NOTE: Record<string, string> = {
  B51: "the 5-page laptop price search",
  B60: "the three-site release-date task",
};

function ProductCard({ p }: { p: ProductView }) {
  const w = p.arms.atlas_warm;
  const cold = p.arms.atlas_cold;
  const bu = p.arms.browser_use;
  const pw = p.arms.playwright_mcp;
  const maxT = Math.max(...ARM_IDS.map((a) => p.arms[a].med_s));
  const misses = p.tasks.filter((t) => !t.results.atlas_warm.passed);
  const missText = (t: Bench60Task) => {
    const what = MISS_NOTE[shortId(t.id)] ?? p.cats.find((c) => c.tasks.includes(t))?.label ?? "";
    const others = [t.results.browser_use?.passed, t.results.playwright_mcp?.passed].filter(Boolean).length;
    return `${what} (${shortId(t.id)})${others === 2 ? ", which both baselines solved" : others === 1 ? ", which one baseline solved" : ""}`;
  };
  const payT = payback(cold.med_s, w.med_s, bu.med_s);
  const payC = payback(cold.usd_per_task, w.usd_per_task, bu.usd_per_task);
  const cases =
    p.key === "compass"
      ? [
          { label: "Saved plan", tasks: p.tasks.filter((t) => t.results.atlas_warm.usd === 0) },
          { label: "Re-checked live", tasks: p.tasks.filter((t) => t.results.atlas_warm.usd > 0) },
        ].map((c) => ({ ...c, s: summarize(c.tasks, "atlas_warm"), b: summarize(c.tasks, "browser_use") }))
      : [];

  return (
    <div
      className="flex flex-col rounded-lg border bg-surface p-5 sm:p-6"
      style={{ borderColor: `${p.color}80`, borderTopWidth: 4, borderTopColor: p.color }}
    >
      <div className="flex items-center justify-between gap-3">
        <span className="font-mono text-xs font-semibold tracking-wide" style={{ color: p.color }}>
          {p.name.toUpperCase()} · {p.what.toUpperCase()}
        </span>
        <span className="font-mono text-xs text-stone">{w.n} tasks</span>
      </div>

      {cases.length === 0 ? (
        <div className="mt-3 flex flex-wrap items-baseline gap-x-3 gap-y-1">
          <span className="font-mono text-5xl font-semibold" style={{ color: p.color }}>
            {(bu.med_s / w.med_s).toFixed(1)}×
          </span>
          <span className="text-sm text-warm-ink">faster than Browser-Use when a task is repeated (median {fmtS(w.med_s)} vs {fmtS(bu.med_s)})</span>
        </div>
      ) : (
        <div className="mt-3 grid grid-cols-1 gap-3 sm:grid-cols-2">
          {cases.map((c) => {
            const faster = c.s.med_s < c.b.med_s;
            return (
              <div key={c.label} className="rounded border border-stage-border bg-[#100d0b] p-3">
                <div className="text-xs font-semibold text-warm-ink">{c.label} · {c.s.n} tasks</div>
                <div className="mt-1 font-mono text-3xl font-semibold" style={{ color: faster ? p.color : "#f4efe8" }}>
                  {fmtS(c.s.med_s)}
                </div>
                <div className="mt-1 font-mono text-xs" style={{ color: faster ? p.color : "#df7171" }}>
                  {faster ? `${(c.b.med_s / c.s.med_s).toFixed(0)}× faster` : `▼ ${(c.s.med_s / c.b.med_s).toFixed(1)}× slower`} than Browser-Use ({fmtS(c.b.med_s)})
                </div>
                <div className="mt-1 text-xs text-stone">
                  median · {c.s.passed}/{c.s.n} solved · {fmtK(c.s.usd_per_task)} per 1,000 tasks
                </div>
                <p className="mt-1.5 text-xs text-stone">
                  {faster ? "Replays the whole multi-site plan with no model calls." : "Asks whether something is missing, so it re-reads the live sites rather than trust an old answer."}
                </p>
              </div>
            );
          })}
        </div>
      )}

      <ul className="mt-4 flex flex-col gap-1.5 text-sm text-stone">
        <li>
          <span className="text-warm-ink">Solved {w.passed} of {w.n} on repeat</span> (Browser-Use {bu.passed}, Playwright MCP {pw.passed}).
          {misses.length > 0 && (
            <> {misses.length === 1 ? "One miss" : `${misses.length} misses`}: {misses.map(missText).join("; ")}.</>
          )}
        </li>
        <li>
          <span className="text-warm-ink">First visit is slower</span> ({fmtS(cold.med_s)} median) while {p.name} learns.{" "}
          {payT && <>Counting that visit, it is ahead of Browser-Use on time by the {ordinal(payT)} run</>}
          {payC ? <> and on cost by the {ordinal(payC)}.</> : <>; on cost it stays above Browser-Use unless the plan is saved.</>}
          {cases.length > 0 && (
            <> That uses medians over all {w.n} tasks; the {cases[1].s.n} re-checked tasks on their own ({fmtS(cases[1].s.med_s)} vs {fmtS(cases[1].b.med_s)}) never catch up.</>
          )}
        </li>
      </ul>

      <div className="mt-5 grid grid-cols-[1fr_52px_48px_80px] items-center gap-x-3 gap-y-2 border-t border-stage-border pt-4 text-sm sm:grid-cols-[140px_1fr_52px_48px_80px]">
        <span className="hidden font-mono text-[11px] text-stone sm:block">Agent</span>
        <span className="font-mono text-[11px] text-stone">Median time</span>
        <span />
        <span className="text-right font-mono text-[11px] text-stone">Solved</span>
        <span className="text-right font-mono text-[11px] text-stone">Avg cost per 1,000 tasks</span>
        {ARM_IDS.map((a) => {
          const s = p.arms[a];
          const mine = a === "atlas_warm";
          return (
            <div key={a} className="contents">
              <span className={`col-span-4 mt-1.5 text-[13px] sm:col-span-1 sm:mt-0 ${mine ? "font-semibold text-warm-ink" : "text-stone"}`}>
                {mine && cases.length > 0 ? `${p.name}, repeat (all ${s.n})` : armLabel(p, a)}
              </span>
              <span className="h-3 rounded-sm" style={{ width: `${Math.max(2, (s.med_s / maxT) * 100)}%`, background: armColor(p, a) }} />
              <span className="text-right font-mono text-xs" style={{ color: mine ? p.color : "#d6cec4" }}>{fmtS(s.med_s)}</span>
              <span className="text-right font-mono text-xs text-warm-ink">{s.passed}/{s.n}</span>
              <span className="text-right font-mono text-xs" style={{ color: mine ? p.color : "#a89f95" }}>{fmtK(s.usd_per_task)}</span>
              {mine &&
                cases.map((c) => (
                  <div key={c.label} className="contents">
                    <span className="col-span-4 text-xs text-stone sm:col-span-1 sm:pl-3">↳ {c.label.toLowerCase()} ({c.s.n})</span>
                    <span className="h-1.5 rounded-sm" style={{ width: `${Math.max(2, (c.s.med_s / maxT) * 100)}%`, background: `${p.color}99` }} />
                    <span className="text-right font-mono text-xs text-stone">{fmtS(c.s.med_s)}</span>
                    <span className="text-right font-mono text-xs text-stone">{c.s.passed}/{c.s.n}</span>
                    <span className="text-right font-mono text-xs text-stone">{fmtK(c.s.usd_per_task)}</span>
                  </div>
                ))}
            </div>
          );
        })}
      </div>
      {cases.length > 0 && (
        <p className="mt-3 text-xs text-stone">
          The all-{w.n} median mixes both kinds of repeat. On average (mean) a Compass repeat takes {fmtS(w.mean_s)}, slower than Browser-Use&apos;s{" "}
          {fmtS(bu.mean_s)}: the live re-checks pull it up.
        </p>
      )}
      <p className="mt-3 text-xs text-stone">
        Bars share one scale within this card. Mean / 90th-percentile time:{" "}
        {ARM_IDS.filter((a) => a !== "atlas_cold").map((a, i) => (
          <span key={a}>
            {i > 0 && " · "}
            {a === "atlas_warm" ? `${p.name} repeat` : a === "browser_use" ? "Browser-Use" : "Playwright MCP"} {fmtS(p.arms[a].mean_s)} / {fmtS(p.arms[a].p90_s)}
          </span>
        ))}
        .
      </p>
      <p className="mt-2 flex-1 text-xs text-stone">
        Not solved = the agent stopped without an answer or hit an error. No agent, ours or the baselines, ever claimed a wrong answer as finished.
      </p>
      <a href={`#${p.key}`} className="mt-3 inline-flex min-h-[44px] items-center font-mono text-xs font-semibold hover:underline" style={{ color: p.color }}>
        See {p.name} by task type ↓
      </a>
    </div>
  );
}

/* -------------------------------------------------------------------------- */
/* Which product handled which task                                           */
/* -------------------------------------------------------------------------- */

const TIER_HINT: Record<string, string> = {
  Standard: "one page",
  Moderate: "search or paging",
  Complex: "apps, traps, multi-site",
  Frontier: "hardest tests",
};

export function WhoSolvedWhat({ products }: { products: ProductView[] }) {
  const [sel, setSel] = useState<{ p: ProductView; t: Bench60Task } | null>(null);
  const detailRef = useRef<HTMLDivElement>(null);
  const pick = (v: { p: ProductView; t: Bench60Task }) => {
    setSel(v);
    requestAnimationFrame(() => detailRef.current?.scrollIntoView({ behavior: "smooth", block: "nearest" }));
  };

  return (
    <div className="rounded-lg border border-stage-border bg-surface p-5 sm:p-6">
      <h3 className="text-lg font-semibold text-warm-ink">Which product handled which task</h3>
      <p className="mt-0.5 text-sm text-stone">
        One square per task, easiest first. One-site tasks go to <span className="text-copper">Atlas</span>; once a task needs
        several sites, <span className="text-sage">Compass</span> takes it.
      </p>

      <div className="mt-5 flex flex-col gap-4 sm:hidden">
        {TIERS.map((tier) => (
          <div key={tier}>
            <div className="font-mono text-[11px] font-semibold uppercase tracking-wide text-warm-ink">
              {tier} <span className="font-normal normal-case text-stone">· {TIER_HINT[tier]}</span>
            </div>
            {products.map((p) => {
              const ts = p.cats.filter((c) => c.complexity === tier).flatMap((c) => c.tasks);
              if (!ts.length) return null;
              return (
                <div key={p.key} className="mt-1.5 flex items-start gap-2">
                  <span className="w-16 shrink-0 pt-2 text-xs font-semibold" style={{ color: p.color }}>{p.name} {ts.length}</span>
                  <div className="flex flex-wrap gap-2">
                    {ts.map((t) => (
                      <Square key={t.id} p={p} t={t} active={sel?.t.id === t.id} onSel={pick} size={32} />
                    ))}
                  </div>
                </div>
              );
            })}
          </div>
        ))}
      </div>

      <div className="mt-5 hidden grid-cols-[84px_repeat(4,minmax(0,1fr))] gap-x-3 gap-y-3 sm:grid">
        <div />
        {TIERS.map((tier) => (
          <div key={tier} className="min-w-0">
            <div className="truncate font-mono text-[11px] font-semibold uppercase tracking-wide text-warm-ink sm:text-[11px]">{tier}</div>
            <div className="hidden truncate text-[11px] text-stone sm:block">{TIER_HINT[tier]}</div>
          </div>
        ))}
        {products.map((p) => (
          <Row key={p.key} p={p} sel={sel} onSel={pick} />
        ))}
      </div>

      <div className="mt-4 flex flex-wrap items-center gap-x-4 gap-y-1 font-mono text-[11px] text-stone">
        <span className="inline-flex items-center gap-1.5"><span className="h-3 w-3 rounded-sm bg-copper" /> Atlas solved</span>
        <span className="inline-flex items-center gap-1.5"><span className="h-3 w-3 rounded-sm bg-sage" /> Compass solved</span>
        <span className="inline-flex items-center gap-1.5"><span className="h-3 w-3 rounded-sm border-2 border-copper" /><span className="h-3 w-3 rounded-sm border-2 border-sage" /> not solved</span>
      </div>

      <div ref={detailRef} className="mt-3 min-h-[64px] scroll-mb-4 rounded border border-stage-border bg-[#100d0b] px-3 py-2.5 text-xs" aria-live="polite">
        {sel ? (
          <div className="flex flex-col gap-1">
            <div className="flex flex-wrap gap-x-3 font-mono">
              <span className="font-semibold text-warm-ink">{shortId(sel.t.id)}</span>
              <span style={{ color: sel.p.color }}>{sel.p.name}</span>
              <span className="text-stone">{sites(sel.t)}</span>
            </div>
            <p className="text-stone">{sel.t.prompt.slice(0, 200)}{sel.t.prompt.length > 200 ? "…" : ""}</p>
            <ResultChips p={sel.p} t={sel.t} />
          </div>
        ) : (
          <span className="text-stone">Tap any square to see that task and how every agent did.</span>
        )}
      </div>
    </div>
  );
}

function Row({ p, sel, onSel }: { p: ProductView; sel: { p: ProductView; t: Bench60Task } | null; onSel: (v: { p: ProductView; t: Bench60Task }) => void }) {
  return (
    <>
      <div className="flex flex-col justify-center border-l-4 pl-2" style={{ borderColor: p.color }}>
        <span className="text-sm font-semibold" style={{ color: p.color }}>{p.name}</span>
        <span className="font-mono text-[11px] text-stone">{p.tasks.length} tasks</span>
      </div>
      {TIERS.map((tier) => {
        const tasks = p.cats.filter((c) => c.complexity === tier).flatMap((c) => c.tasks);
        return (
          <div key={tier} className="flex min-h-[52px] flex-wrap content-start gap-1.5 rounded p-1.5" style={{ background: tasks.length ? p.tint : "transparent" }}>
            {tasks.length === 0 && <span className="self-center font-mono text-[11px] text-[#5a5047]">none</span>}
            {tasks.map((t) => (
              <Square key={t.id} p={p} t={t} active={sel?.t.id === t.id} onSel={onSel} size={24} />
            ))}
          </div>
        );
      })}
    </>
  );
}

function Square({ p, t, active, onSel, size }: { p: ProductView; t: Bench60Task; active: boolean; onSel: (v: { p: ProductView; t: Bench60Task }) => void; size: number }) {
  const ok = t.results.atlas_warm.passed;
  return (
    <button
      type="button"
      aria-pressed={active}
      aria-label={`${shortId(t.id)}: ${p.name} ${ok ? "solved" : "not solved"}`}
      title={`${shortId(t.id)} · ${sites(t)}`}
      onClick={() => onSel({ p, t })}
      className="group -m-1 shrink-0 cursor-pointer rounded p-1 focus-visible:outline focus-visible:outline-2 focus-visible:outline-warm-ink"
    >
      <span
        className="block rounded-[3px] transition group-hover:scale-110 group-hover:brightness-125"
        style={{
          width: size,
          height: size,
          background: ok ? p.color : "transparent",
          border: ok ? "none" : `2px solid ${p.color}`,
          boxShadow: active ? "0 0 0 2px #100d0b, 0 0 0 4px #f4efe8" : "none",
        }}
      />
    </button>
  );
}

function ResultChips({ p, t }: { p: ProductView; t: Bench60Task }) {
  return (
    <div className="flex flex-wrap gap-1.5 font-mono text-[11px]">
      {ARM_IDS.map((a) => {
        const r = t.results[a];
        if (!r) return null;
        const mine = a === "atlas_warm";
        return (
          <span
            key={a}
            className="whitespace-nowrap rounded border px-1.5 py-0.5"
            style={{ borderColor: mine ? `${p.color}88` : "#2a231d", color: mine ? p.color : "#a89f95" }}
          >
            {a === "atlas_warm" ? `${p.name} repeat` : a === "atlas_cold" ? "first visit" : a === "browser_use" ? "Browser-Use" : "Playwright"}{" "}
            <span className={r.passed ? "text-warm-ink" : "text-wrong"}>{r.passed ? "✓" : "✗"}</span> {fmtS(r.wall_s)}
          </span>
        );
      })}
    </div>
  );
}

/* -------------------------------------------------------------------------- */
/* Product section: time by task type, each row expands to its tasks          */
/* -------------------------------------------------------------------------- */

export function ProductSection({ p, intro, children }: { p: ProductView; intro: string; children?: React.ReactNode }) {
  const [open, setOpen] = useState<string | null>(null);
  const maxS = Math.max(...p.cats.flatMap((c) => [c.arms.atlas_warm.med_s, c.arms.browser_use.med_s, c.arms.playwright_mcp.med_s]), 1);
  const ticks = [0, 5, 10, 15].filter((t) => t <= maxS);
  const bars = [
    { arm: "atlas_warm", label: `${p.name}, repeat`, color: p.color },
    { arm: "browser_use", label: "Browser-Use", color: BU_COLOR },
    { arm: "playwright_mcp", label: "Playwright MCP", color: PW_COLOR },
  ];

  return (
    <section
      id={p.key}
      className="scroll-mt-20 rounded-xl border p-4 sm:p-8"
      style={{ borderColor: `${p.color}55`, background: p.tint, borderLeftWidth: 6, borderLeftColor: p.color }}
    >
      <p className="font-mono text-xs font-semibold tracking-wide" style={{ color: p.color }}>
        {p.name.toUpperCase()} · {p.what.toUpperCase()} · {p.tasks.length} TASKS
      </p>
      <h2 className="mt-1 text-2xl font-semibold tracking-tight text-warm-ink sm:text-3xl">{p.name} by task type</h2>
      <p className="mt-1.5 max-w-3xl text-sm text-stone">{intro}</p>

      {children}

      <div className="mt-6 rounded-lg border border-stage-border bg-surface p-4 sm:p-5">
        <div className="flex flex-wrap items-end justify-between gap-2">
          <h3 className="text-base font-semibold text-warm-ink">Median time per task type, simplest first</h3>
          <div className="flex flex-wrap gap-x-4 gap-y-1 font-mono text-[11px] text-stone">
            {bars.map((b) => (
              <span key={b.arm} className="inline-flex items-center gap-1.5">
                <span className="h-2.5 w-4 rounded-sm" style={{ background: b.color }} /> {b.label}
              </span>
            ))}
          </div>
        </div>
        <p className="mt-0.5 text-xs text-stone">Shorter bar = faster. Speed-up is compared with Browser-Use. Open a row to see its tasks.</p>

        <div className="mt-4 grid grid-cols-1 gap-4 sm:grid-cols-[270px_1fr_110px] sm:px-2" aria-hidden="true">
          <span className="hidden sm:block" />
          <span className="relative h-4 font-mono text-[11px] text-stone">
            {ticks.map((t) => (
              <span key={t} className="absolute -translate-x-1/2" style={{ left: `${(t / maxS) * 85}%` }}>{t}s</span>
            ))}
          </span>
          <span />
        </div>
        <ul className="mt-1 divide-y divide-stage-border border-y border-stage-border">
          {p.cats.map((c) => {
            const w = c.arms.atlas_warm.med_s;
            const bu = c.arms.browser_use.med_s;
            const slower = w > bu;
            const ratio = w < 0.005 ? "instant" : slower ? `${(w / bu).toFixed(1)}× slower` : `${(bu / w).toFixed(1)}× faster`;
            const isOpen = open === c.id;
            return (
              <li key={c.id}>
                <button
                  type="button"
                  aria-expanded={isOpen}
                  onClick={() => setOpen(isOpen ? null : c.id)}
                  className="grid w-full cursor-pointer grid-cols-1 gap-2 rounded py-3 text-left transition hover:bg-surface-2 focus-visible:outline focus-visible:outline-2 focus-visible:outline-warm-ink sm:grid-cols-[270px_1fr_110px] sm:items-center sm:gap-4 sm:px-2"
                >
                  <span className="block">
                    <span className="block text-sm font-semibold text-warm-ink">
                      <span className="mr-1.5 inline-block w-4 text-base leading-none" style={{ color: p.color }}>{isOpen ? "▾" : "▸"}</span>
                      {c.label}
                    </span>
                    <span className="mt-0.5 block font-mono text-[11px] text-stone sm:ml-[22px]">
                      {c.complexity} · {c.tasks.length} task{c.tasks.length > 1 ? "s" : ""} · first visit {fmtS(c.arms.atlas_cold.med_s)}
                      {(() => {
                        const instant = c.tasks.filter((t) => t.results.atlas_warm.wall_s < 0.005).length;
                        return instant > 0 ? ` · incl. ${instant} instant refusal${instant > 1 ? "s" : ""}` : "";
                      })()}
                    </span>
                  </span>
                  <span className="relative flex flex-col gap-1">
                    {ticks.map((t) => (
                      <span key={t} aria-hidden="true" className="pointer-events-none absolute -inset-y-1 w-px bg-[#2a231d] sm:-inset-y-3" style={{ left: `${(t / maxS) * 85}%` }} />
                    ))}
                    {bars.map((b) => {
                      const v = c.arms[b.arm].med_s;
                      return (
                        <span key={b.arm} className="relative flex items-center gap-2">
                          <span className="h-2.5 rounded-sm" style={{ width: `${Math.max(1, (v / maxS) * 85)}%`, background: b.color }} />
                          <span className="font-mono text-[11px]" style={{ color: b.arm === "atlas_warm" ? p.color : "#a89f95" }}>{fmtS(v)}</span>
                        </span>
                      );
                    })}
                  </span>
                  <span className="font-mono text-sm font-semibold sm:text-right" style={{ color: slower ? "#df7171" : p.color }}>
                    {slower ? "▼ " : ""}{ratio}
                  </span>
                </button>
                {isOpen && (
                  <div className="pb-4 sm:px-2">
                    <p className="max-w-3xl text-xs text-stone">{c.description}</p>
                    <ul className="mt-3 flex flex-col gap-2">
                      {c.tasks.map((t) => (
                        <li key={t.id} className="rounded border border-stage-border bg-[#100d0b] p-3 text-xs">
                          <div className="font-mono">
                            <span className="font-semibold text-warm-ink">{shortId(t.id)}</span> <span className="text-stone">· {sites(t)}</span>
                          </div>
                          <p className="mt-1 text-stone">{t.prompt.slice(0, 160)}{t.prompt.length > 160 ? "…" : ""}</p>
                          <div className="mt-2">
                            <ResultChips p={p} t={t} />
                          </div>
                        </li>
                      ))}
                    </ul>
                    <p className="mt-2 font-mono text-[11px] text-stone">✓ solved · ✗ not solved (stopped without an answer or hit an error)</p>
                  </div>
                )}
              </li>
            );
          })}
        </ul>
      </div>
    </section>
  );
}
