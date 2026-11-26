"use client";

import {
  createContext,
  useContext,
  useEffect,
  useId,
  useLayoutEffect,
  useMemo,
  useRef,
  useState,
  type FocusEvent,
  type HTMLAttributes,
  type KeyboardEvent,
  type PointerEvent,
  type ReactNode,
} from "react";
import type { Baseline, Failure, MappingRow, Row } from "@/data/atlas";

/* ───────── tooltip ───────── */

type TipRow = [string, string | number];
type TipState = { owner: string; title: string; rows: TipRow[]; x: number; y: number } | null;
type TipApi = {
  owner: string | null;
  show: (next: NonNullable<TipState>) => void;
  hide: (owner: string) => void;
};
const TOOLTIP_ID = "atlas-chart-tooltip";
const TipCtx = createContext<TipApi>({ owner: null, show: () => {}, hide: () => {} });

export function TipLayer({ children }: { children: ReactNode }) {
  const [tip, setTip] = useState<TipState>(null);
  const ref = useRef<HTMLDivElement>(null);
  const [pos, setPos] = useState({ left: 0, top: 0 });
  const api = useMemo<TipApi>(
    () => ({
      owner: tip?.owner ?? null,
      show: (next) => setTip(next),
      hide: (owner) => setTip((prev) => (prev?.owner === owner ? null : prev)),
    }),
    [tip?.owner],
  );
  useLayoutEffect(() => {
    if (!tip || !ref.current) return;
    const r = ref.current.getBoundingClientRect();
    let left = tip.x + 14;
    let top = tip.y + 14;
    if (left + r.width > innerWidth - 8) left = tip.x - r.width - 14;
    if (top + r.height > innerHeight - 8) top = tip.y - r.height - 14;
    setPos({ left: Math.max(8, left), top: Math.max(8, top) });
  }, [tip]);
  return (
    <TipCtx.Provider value={api}>
      {children}
      {tip && (
        <div ref={ref} id={TOOLTIP_ID} className="tip" role="tooltip" style={pos}>
          <div className="tt">{tip.title}</div>
          {tip.rows.map(([a, b]) => (
            <div className="tr" key={a}>
              <span>{a}</span>
              <span>{b}</span>
            </div>
          ))}
        </div>
      )}
    </TipCtx.Provider>
  );
}

function useTip(title: string, rows: TipRow[]) {
  const { owner: activeOwner, show: setTip, hide: clearTip } = useContext(TipCtx);
  const owner = useId();
  const show = (x: number, y: number) => setTip({ owner, title, rows, x, y });
  const hide = () => clearTip(owner);
  return {
    "aria-describedby": activeOwner === owner ? TOOLTIP_ID : undefined,
    onPointerMove: (e: PointerEvent) => show(e.clientX, e.clientY),
    onPointerLeave: hide,
    onFocus: (e: FocusEvent) => {
      const r = e.currentTarget.getBoundingClientRect();
      show(r.left + r.width / 2, r.bottom);
    },
    onBlur: hide,
    onKeyDown: (e: KeyboardEvent) => {
      if (e.key === "Escape") {
        hide();
        e.stopPropagation();
      }
    },
  };
}

function Tip({ title, rows, label, children }: { title: string; rows: TipRow[]; label: string; children: ReactNode }) {
  const h = useTip(title, rows);
  return <g tabIndex={0} role="img" aria-label={label} {...h}>{children}</g>;
}

function TipDiv({ title, rows, label, ...rest }: { title: string; rows: TipRow[]; label: string } & HTMLAttributes<HTMLDivElement>) {
  const h = useTip(title, rows);
  return <div tabIndex={0} role="img" {...rest} aria-label={label} {...h} />;
}

/** Width of the chart box; starts at a typical desktop width so the server renders a real chart. */
function useWidth<T extends HTMLElement>(initial: number) {
  const ref = useRef<T>(null);
  const [w, setW] = useState(initial);
  const [measured, setMeasured] = useState(false);
  useEffect(() => {
    if (!ref.current) return;
    const ro = new ResizeObserver(([e]) => {
      setW(Math.round(e.contentRect.width));
      setMeasured(true);
    });
    ro.observe(ref.current);
    return () => ro.disconnect();
  }, []);
  return [ref, w, measured] as const;
}

const median = (xs: number[]) => {
  const s = [...xs].sort((a, b) => a - b);
  const n = s.length;
  return n % 2 ? s[(n - 1) / 2] : (s[n / 2 - 1] + s[n / 2]) / 2;
};

function Ticks({ ticks, x, y, h, w, fmt }: { ticks: number[]; x: (v: number) => number; y: number; h: number; w: number; fmt: (v: number) => string }) {
  const anchorFor = (pos: number): "start" | "middle" | "end" => (pos < 24 ? "start" : pos > w - 32 ? "end" : "middle");
  return (
    <>
      {ticks.map((t) => (
        <g key={t}>
          <line x1={x(t)} x2={x(t)} y1={0} y2={h} stroke="var(--line)" />
          <text x={x(t)} y={y} textAnchor={anchorFor(x(t))} fill="var(--muted)" fontSize={10.5}>
            {fmt(t)}
          </text>
        </g>
      ))}
    </>
  );
}

/* ───────── hero beeswarm ───────── */

const PH: Record<string, string> = { A: "A · first write", B: "B · reworded", C: "C · new value", D: "D · exact repeat", BU: "browser_use · every time" };
const LANES = ["A", "B", "C", "D", "BU"];

export function Swarm({ rows }: { rows: Row[] }) {
  const [ref, W, measured] = useWidth<HTMLDivElement>(1180);
  const svgRef = useRef<SVGSVGElement>(null);
  const animated = useRef(false);
  const narrow = W < 640;
  const left = narrow ? 8 : 132;
  const right = 12;
  const rowH = narrow ? 96 : 84;
  const H = rowH * LANES.length + 30;
  const r = narrow ? 3.6 : 4.6;
  const lo = Math.log10(0.25);
  const hi = Math.log10(80);
  const x = (v: number) => left + ((Math.log10(Math.max(v, 0.25)) - lo) / (hi - lo)) * (W - left - right);

  const lanes = useMemo(() => {
    if (!W) return [];
    return LANES.map((ph) => {
      const pts = rows
        .filter((d) => d[0] === ph)
        .map((d) => ({ d, px: x(d[2]), dy: 0 }))
        .sort((a, b) => a.px - b.px);
      const placed: typeof pts = [];
      const step = r * 2 + 1.2;
      const maxDy = Math.max(0, rowH / 2 - r - 5);
      const candidates: number[] = [];
      for (let k = 0; ; k++) {
        const dy = (k % 2 ? 1 : -1) * Math.ceil(k / 2) * step;
        if (Math.abs(dy) > maxDy) break;
        candidates.push(dy);
      }
      for (const o of pts) {
        let bestDy = 0;
        let bestCollisions = Infinity;
        for (const dy of candidates) {
          const collisions = placed.filter((p) => Math.abs(p.px - o.px) < r * 2 + 1 && Math.abs(p.dy - dy) < r * 2 + 1).length;
          if (collisions === 0) {
            bestDy = dy;
            bestCollisions = 0;
            break;
          }
          if (collisions < bestCollisions) {
            bestDy = dy;
            bestCollisions = collisions;
          }
        }
        o.dy = bestDy;
        placed.push(o);
      }
      return { ph, pts, med: median(pts.map((p) => p.d[2])) };
    });
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [rows, W]);

  useEffect(() => {
    if (animated.current || !measured || !W || !svgRef.current) return;
    animated.current = true;
    if (matchMedia("(prefers-reduced-motion: reduce)").matches || navigator.webdriver) return;
    svgRef.current.querySelectorAll<SVGCircleElement>("circle[data-i]").forEach((c) => {
      const i = Number(c.dataset.i);
      const lane = Number(c.dataset.lane);
      const from = x(40) - Number(c.getAttribute("cx"));
      c.animate(
        [
          { transform: `translateX(${from}px)`, opacity: 0 },
          { transform: "translateX(0)", opacity: 1 },
        ],
        { duration: 900, delay: i * 12 + lane * 90, easing: "cubic-bezier(.2,.7,.2,1)", fill: "backwards" },
      );
    });
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [measured, W]);

  return (
    <div className="chart" ref={ref}>
      {W > 0 && (
        <svg ref={svgRef} viewBox={`0 0 ${W} ${H}`} height={H} role="group" aria-label="Seconds per task for each phase, one dot per task">
          <Ticks ticks={[0.3, 1, 3, 10, 30]} x={x} y={H - 8} h={rowH * LANES.length} w={W} fmt={(t) => `${t} s`} />
          {lanes.length === LANES.length && (
            <line x1={x(lanes[4].med)} x2={x(lanes[4].med)} y1={4} y2={rowH * 4} stroke="var(--muted)" strokeDasharray="3 4" opacity={0.7} />
          )}
          {lanes.map(({ ph, pts, med }, li) => {
            const cy = rowH * li + rowH / 2;
            return (
              <g key={ph}>
                {li > 0 && <line x1={0} x2={W} y1={rowH * li} y2={rowH * li} stroke="var(--line)" strokeDasharray="2 4" />}
                <text x={narrow ? left : 0} y={narrow ? rowH * li + 14 : cy + 4} fill="var(--text)" fontSize={narrow ? 10 : 11.5}>
                  {PH[ph]}
                </text>
                <line x1={x(med)} x2={x(med)} y1={cy - rowH / 2 + 10} y2={cy + rowH / 2 - 6} stroke="var(--text)" strokeWidth={1.5} opacity={0.55} />
                <text x={x(med) + 6} y={cy - rowH / 2 + 20} fill="var(--muted)" fontSize={10}>
                  median {med.toFixed(1)} s
                </text>
                {pts.map(({ d, px, dy }, i) => {
                  const [, site, lat, ok, ext, fa, path, usd, calls] = d;
                  const bu = ph === "BU";
                  const reuse = !(path === "write" || path === "none");
                  const col = bu ? "var(--muted)" : ext ? "var(--external)" : reuse ? "var(--reuse)" : "var(--first)";
                  const filled = ok || ext;
                  const status = ext ? "external (site down / blocked)" : fa ? "false accept" : ok ? "passed" : bu ? "failed (said so)" : "failed (abstained)";
                  const how = bu ? "browser_use, no memory" : path === "write" ? "wrote new script" : path === "none" ? "no script" : `reused (${path})`;
                  return (
                    <Tip
                      key={i}
                      title={site}
                      label={`${site}, ${PH[ph]}: ${status}, ${lat.toFixed(2)} seconds, ${how}, ${calls} ${bu ? "agent steps" : "model calls"}, cost $${usd.toFixed(4)}.`}
                      rows={[
                        ["phase", PH[ph]],
                        ["time", `${lat.toFixed(2)} s`],
                        ["how", how],
                        [bu ? "agent steps" : "model calls", calls],
                        ["cost", `$${usd.toFixed(4)}`],
                        ["result", status],
                      ]}
                    >
                      <circle cx={px} cy={cy + dy} r={r + 5} fill="transparent" />
                      <circle
                        data-i={i}
                        data-lane={li}
                        cx={px}
                        cy={cy + dy}
                        r={r}
                        fill={filled ? col : "var(--surface)"}
                        stroke={filled ? "var(--surface)" : col}
                        strokeWidth={filled ? 1.5 : 2}
                      />
                    </Tip>
                  );
                })}
              </g>
            );
          })}
        </svg>
      )}
    </div>
  );
}

/* ───────── reuse ladder ───────── */

type Ladder = { phase: string; pass: string; median: number; p90: number; calls: number; usd: number; reused: string };

export function LadderChart({ data, refLine }: { data: Ladder[]; refLine?: { label: string; value: number } }) {
  const [ref, W] = useWidth<HTMLDivElement>(640);
  const left = W < 520 ? 104 : 124;
  const right = 64;
  const rh = 34;
  const H = rh * data.length + 28;
  const x = (v: number) => left + (v / 26) * (W - left - right);
  return (
    <div className="chart" ref={ref}>
      {W > 0 && (
        <svg viewBox={`0 -18 ${W} ${H + 18}`} height={H + 18} role="group" aria-label="Median and p90 seconds per phase">
          <Ticks ticks={[0, 5, 10, 15, 20, 25]} x={x} y={H - 6} h={rh * data.length} w={W} fmt={(t) => `${t} s`} />
          {refLine && (
            <g>
              <line x1={x(refLine.value)} x2={x(refLine.value)} y1={-6} y2={rh * data.length} stroke="var(--text)" strokeDasharray="3 4" opacity={0.6} />
              <text x={x(refLine.value) + 5} y={-8} fill="var(--muted)" fontSize={10}>
                {refLine.label}
              </text>
            </g>
          )}
          {data.map((d, i) => {
            const y = i * rh + rh / 2;
            const col = i === 3 ? "var(--reuse)" : i === 0 ? "var(--first)" : "var(--muted)";
            return (
              <Tip
                key={d.phase}
                title={d.phase}
                label={`${d.phase}: pass ${d.pass}, median ${d.median} seconds, p90 ${d.p90} seconds, ${d.calls} calls per task, $${d.usd} per task, reused ${d.reused}.`}
                rows={[["pass", d.pass], ["median", `${d.median} s`], ["p90", `${d.p90} s`], ["calls / task", d.calls], ["$ / task", `$${d.usd}`]]}
              >
                <rect x={0} y={y - rh / 2} width={W} height={rh} fill="transparent" />
                <text x={0} y={y + 4} fill="var(--text)" fontSize={11}>
                  {d.phase}
                </text>
                <rect x={x(0)} y={y - 5} width={x(d.p90) - x(0)} height={10} rx={4} fill={col} opacity={0.28} />
                <rect x={x(0)} y={y - 5} width={x(d.median) - x(0)} height={10} rx={4} fill={col} />
                <text x={x(d.p90) + 8} y={y + 4} fill="var(--muted)" fontSize={10.5}>
                  {d.median} / {d.p90}
                </text>
              </Tip>
            );
          })}
        </svg>
      )}
    </div>
  );
}

/* ───────── outcomes ───────── */

export function Outcomes({ rows }: { rows: Row[] }) {
  const ext = rows.filter((d) => d[4]).length;
  const fa = rows.filter((d) => d[5]).length;
  const pass = rows.filter((d) => d[3] && !d[4]).length;
  const abst = rows.length - ext - fa - pass;
  const parts: [string, number, string][] = [
    ["passed", pass, "var(--pass)"],
    ["abstained (ours)", abst, "var(--abstain)"],
    ["external", ext, "var(--external)"],
    ["false accept", fa, "var(--fa)"],
  ];
  return (
    <>
      <div className="ob" role="group" aria-label={parts.map(([n, v]) => `${n} ${v}`).join(", ")}>
        {parts.map(([n, v, c]) => (
          <TipDiv
            key={n}
            title={n}
            label={`${n}: ${v} of ${rows.length} rows, ${((v / rows.length) * 100).toFixed(1)}% of outcomes.`}
            rows={[["rows", `${v} of ${rows.length}`], ["share", `${((v / rows.length) * 100).toFixed(1)}%`]]}
            style={{ flex: v, background: c }}
          />
        ))}
      </div>
      <div className="obl">
        {parts.map(([n, v, c]) => (
          <div key={n}>
            <div className="n">{v}</div>
            <div className="t">
              <span className="sw sq" style={{ background: c }} />
              <span className="lab">{n}</span>
            </div>
          </div>
        ))}
      </div>
    </>
  );
}

/* ───────── batching dumbbell ───────── */

export function Dumbbell({ data }: { data: { what: string; detail: string; seq: number; batch: number }[] }) {
  const [ref, W] = useWidth<HTMLDivElement>(640);
  const narrow = W < 520;
  const left = narrow ? 0 : 220;
  const rh = narrow ? 58 : 44;
  const H = rh * data.length + 28;
  const lo = Math.log10(20);
  const hi = Math.log10(4000);
  const x = (v: number) => left + ((Math.log10(v) - lo) / (hi - lo)) * (W - left - 16);
  return (
    <div className="chart" ref={ref}>
      {W > 0 && (
        <svg viewBox={`0 0 ${W} ${H}`} height={H} role="group" aria-label="Sequential vs batch wall time">
          <Ticks ticks={[30, 100, 300, 1000, 3000]} x={x} y={H - 6} h={rh * data.length} w={W} fmt={(t) => `${t} s`} />
          {data.map((d, i) => {
            const y = i * rh + (narrow ? 36 : rh / 2);
            const sp = d.seq / d.batch;
            return (
              <Tip
                key={d.what}
                title={d.what}
                label={`${d.what}: sequential ${d.seq} seconds, batch ${d.batch} seconds, speedup ${sp.toFixed(2)} times. ${d.detail}.`}
                rows={[["sequential", `${d.seq} s`], ["batch", `${d.batch} s`], ["speedup", `${sp.toFixed(2)}×`]]}
              >
                <rect x={0} y={i * rh} width={W} height={rh} fill="transparent" />
                <text x={0} y={narrow ? i * rh + 13 : y - 6} fill="var(--text)" fontSize={11}>
                  {d.what}
                  <tspan x={0} dy={12} fill="var(--muted)" fontSize={9.5}>
                    {d.detail}
                  </tspan>
                </text>
                <line x1={x(d.batch)} x2={x(d.seq)} y1={y} y2={y} stroke="var(--line-2)" strokeWidth={2} />
                <circle cx={x(d.seq)} cy={y} r={6} fill="var(--muted)" stroke="var(--surface)" strokeWidth={2} />
                <circle cx={x(d.batch)} cy={y} r={6} fill="var(--reuse)" stroke="var(--surface)" strokeWidth={2} />
                <text
                  x={(x(d.seq) + x(d.batch)) / 2}
                  y={y - 10}
                  textAnchor="middle"
                  fill="var(--text)"
                  style={{ fontFamily: "var(--display)", fontStretch: "62%", fontWeight: 700, fontSize: 15 }}
                >
                  {sp.toFixed(1)}×
                </text>
              </Tip>
            );
          })}
        </svg>
      )}
    </div>
  );
}

/* ───────── replay latency ───────── */

export function ReplayChart({ data }: { data: { runtime: string; median: number; mean: number; p90: number }[] }) {
  const [ref, W] = useWidth<HTMLDivElement>(430);
  const rh = 50;
  const H = rh * data.length + 28;
  const x = (v: number) => (v / 7.5) * (W - 24);
  return (
    <div className="chart" ref={ref}>
      {W > 0 && (
        <svg viewBox={`0 0 ${W} ${H}`} height={H} role="group" aria-label="Replay latency median to p90 by runtime">
          <Ticks ticks={[0, 2, 4, 6]} x={x} y={H - 6} h={rh * data.length} w={W} fmt={(t) => `${t} s`} />
          {data.map((d, i) => {
            const y = i * rh + 32;
            const last = i === data.length - 1;
            const col = last ? "var(--reuse)" : "var(--muted)";
            return (
              <Tip
                key={d.runtime}
                title={d.runtime}
                label={`${d.runtime}: median ${d.median} seconds, mean ${d.mean} seconds, p90 ${d.p90} seconds, pass 70 of 70 zero-call rows; 4 of 74 candidates excluded.`}
                rows={[["median", `${d.median} s`], ["mean", `${d.mean} s`], ["p90", `${d.p90} s`], ["pass", "70/70 zero-call (4/74 candidates excluded)"]]}
              >
                <rect x={0} y={i * rh} width={W} height={rh} fill="transparent" />
                <text x={0} y={i * rh + 14} fill="var(--text)" fontSize={11}>
                  {d.runtime}
                </text>
                <rect x={x(d.median)} y={y - 4} width={x(d.p90) - x(d.median)} height={8} rx={4} fill={col} opacity={last ? 1 : 0.55} />
                <line x1={x(d.mean)} x2={x(d.mean)} y1={y - 9} y2={y + 9} stroke="var(--text)" strokeWidth={2} />
                <text x={x(d.median) + 6} y={y - 10} fill="var(--muted)" fontSize={10}>
                  med {d.median.toFixed(2)} s
                </text>
                <text x={x(d.p90)} y={y + 17} textAnchor="end" fill="var(--muted)" fontSize={10}>
                  p90 {d.p90.toFixed(2)} s
                </text>
              </Tip>
            );
          })}
        </svg>
      )}
    </div>
  );
}

/* ───────── new-sites matrix ───────── */

const OK = (
  <svg viewBox="0 0 12 12" aria-hidden="true">
    <path d="m2.5 6.3 2.2 2.2 4.8-5" stroke="var(--bg)" strokeWidth="1.8" fill="none" />
  </svg>
);
const DASH = (
  <svg viewBox="0 0 12 12" aria-hidden="true">
    <path d="M3 6h6" stroke="var(--bg)" strokeWidth="1.8" />
  </svg>
);

export function Matrix({ rows }: { rows: Row[] }) {
  const sites = [...new Set(rows.map((d) => d[1]))];
  const round: Record<string, string> = { A: "first visit", C: "variant", D: "repeat" };
  return (
    <div className="mx" role="table" aria-label="Result per task, by site and round">
      <div className="mx-row" role="row">
        <div className="h lab" role="columnheader">site</div>
        {Object.values(round).map((r) => (
          <div className="h lab" role="columnheader" key={r}>
            {r}
          </div>
        ))}
      </div>
      {sites.map((s) => (
        <MatrixRow key={s} site={s} rows={rows} round={round} />
      ))}
    </div>
  );
}

function MatrixRow({ site, rows, round }: { site: string; rows: Row[]; round: Record<string, string> }) {
  return (
    <div className="mx-row" role="row">
      <div className="s" role="rowheader">
        {site}
      </div>
      {Object.keys(round).map((ph) => (
        <div className="cells" role="cell" key={ph}>
          {rows
            .filter((d) => d[1] === site && d[0] === ph)
            .map((d, i) => {
              const result = d[3] ? "passed" : "abstained";
              const detail = `${site}, ${round[ph]}: ${result}. ${d[2].toFixed(1)} seconds, path ${d[6]}, ${d[8]} model calls, ${d[9]} seconds of mapping.`;
              return (
                <TipDiv
                  key={i}
                  className="cell"
                  label={detail}
                  title={site}
                  rows={[["round", round[ph]], ["result", result], ["time", `${d[2].toFixed(1)} s`], ["how", d[6]], ["model calls", d[8]], ["of which mapping", `${d[9]} s`]]}
                >
                  <span className="cellvis" style={{ background: d[3] ? "var(--pass)" : "var(--abstain)" }}>
                    {d[3] ? OK : DASH}
                  </span>
                </TipDiv>
              );
            })}
        </div>
      ))}
    </div>
  );
}

export function SplitBar({ parts }: { parts: [string, number, string][] }) {
  const total = parts.reduce((s, p) => s + p[1], 0);
  return (
    <div className="split">
      {parts.map(([n, v, c]) => (
        <TipDiv
          key={n}
          title={n}
          label={`${n}: mean ${v} seconds, ${((v / total) * 100).toFixed(0)}% of the total.`}
          rows={[["mean seconds", `${v} s`], ["share", `${((v / total) * 100).toFixed(0)}%`]]}
          style={{ flex: v, background: c }}
        />
      ))}
    </div>
  );
}

/* ───────── sortable tables ───────── */

type Col<T> = { label: string; get: (r: T) => string | number; fmt?: (r: T) => ReactNode; wrap?: boolean };

export function SortTable<T>({ rows, cols, initial = 0, filterBy, label }: { rows: T[]; cols: Col<T>[]; initial?: number; filterBy?: (r: T) => string; label: string }) {
  const [k, setK] = useState(initial);
  const [dir, setDir] = useState(-1);
  const [q, setQ] = useState("");
  const shown = rows
    .filter((r) => !filterBy || filterBy(r).toLowerCase().includes(q.toLowerCase()))
    .sort((a, b) => {
      const va = cols[k].get(a);
      const vb = cols[k].get(b);
      return (va > vb ? 1 : va < vb ? -1 : 0) * dir;
    });
  return (
    <>
      {filterBy && (
        <input className="inp" style={{ marginBottom: 12 }} placeholder="Filter by site" aria-label={`Filter ${label}`} value={q} onChange={(e) => setQ(e.target.value)} />
      )}
      <div className="tw">
        <table aria-label={label}>
          <thead>
            <tr>
              {cols.map((c, i) => (
                <th key={c.label} aria-sort={i === k ? (dir > 0 ? "ascending" : "descending") : undefined}>
                  <button
                    type="button"
                    onClick={() => {
                      setDir(i === k ? -dir : -1);
                      setK(i);
                    }}
                  >
                    {c.label}
                  </button>
                </th>
              ))}
            </tr>
          </thead>
          <tbody>
            {shown.length ? (
              shown.map((r, i) => (
                <tr key={i}>
                  {cols.map((c) => (
                    <td key={c.label} className={c.wrap ? "wrapcell" : undefined}>
                      {c.fmt ? c.fmt(r) : c.get(r)}
                    </td>
                  ))}
                </tr>
              ))
            ) : (
              <tr>
                <td colSpan={cols.length} className="muted">
                  Nothing matches that filter.
                </td>
              </tr>
            )}
          </tbody>
        </table>
      </div>
    </>
  );
}

export function MappingTable({ rows }: { rows: MappingRow[] }) {
  return (
    <SortTable
      label="Mapping cost per site"
      rows={rows}
      initial={3}
      filterBy={(r) => r[0]}
      cols={[
        { label: "site", get: (r) => r[0] },
        { label: "status", get: (r) => (r[4] ? 1 : 0), fmt: (r) => (r[4] ? "bot challenge" : "mapped") },
        { label: "templates", get: (r) => r[1] },
        { label: "cost $", get: (r) => r[2], fmt: (r) => `$${r[2].toFixed(3)}` },
        { label: "mapping wall s", get: (r) => r[3], fmt: (r) => r[3].toFixed(1) },
        { label: "$ / template", get: (r) => (r[1] ? r[2] / r[1] : -1), fmt: (r) => (r[1] ? `$${(r[2] / r[1]).toFixed(4)}` : "—") },
      ]}
    />
  );
}

function StatusIcon({ f }: { f: Failure }) {
  const [fill, label, path] = f.external
    ? ["var(--external)", "external", null]
    : f.false_accept
      ? ["var(--fa)", "false accept", "m5.2 5.2 5.6 5.6m0-5.6-5.6 5.6"]
      : ["var(--abstain)", "abstained", "M4.5 8h7"];
  return (
    <span className="status">
      <svg viewBox="0 0 16 16" aria-hidden="true">
        {path ? (
          <>
            <circle cx="8" cy="8" r="7" fill={fill} />
            <path d={path} stroke="var(--bg)" strokeWidth="1.8" />
          </>
        ) : (
          <circle cx="8" cy="8" r="6.5" fill="none" stroke="var(--muted)" strokeWidth="1.5" strokeDasharray="2.5 2" />
        )}
      </svg>
      {label}
    </span>
  );
}

export function FailureTable({ rows }: { rows: Failure[] }) {
  return (
    <SortTable
      label="Every failed row"
      rows={rows}
      initial={2}
      filterBy={(r) => r.site}
      cols={[
        { label: "site", get: (r) => r.site },
        { label: "run", get: (r) => (r.run === "sol" ? "gpt-6.1-sol" : "claude-opus") },
        { label: "phase", get: (r) => r.phase },
        { label: "outcome", get: (r) => (r.external ? 0 : r.false_accept ? 2 : 1), fmt: (r) => <StatusIcon f={r} /> },
        { label: "why", get: (r) => r.reason, wrap: true },
      ]}
    />
  );
}


export function BaselineTable({ rows }: { rows: Arm[] }) {
  return (
    <SortTable
      label="Baseline arms compared"
      rows={rows}
      cols={[
        { label: "arm", get: (r) => r.label },
        { label: "pass", get: (r) => r.pass / r.total, fmt: (r) => `${r.pass}/${r.total}` },
        { label: "median s", get: (r) => r.median },
        { label: "mean s", get: (r) => r.mean },
        { label: "p90 s", get: (r) => r.p90 },
        { label: "$ / task", get: (r) => r.usd, fmt: (r) => `$${r.usd.toFixed(4)}` },
        { label: "wrong", get: (r) => r.wrong },
        { label: "notes", get: (r) => r.note, wrap: true },
      ]}
    />
  );
}

export function LadderTable({ rows }: { rows: Ladder[] }) {
  return (
    <SortTable
      label="Reuse ladder detail"
      rows={rows}
      cols={[
        { label: "phase", get: (r) => r.phase },
        { label: "pass", get: (r) => r.pass },
        { label: "median s", get: (r) => r.median },
        { label: "p90 s", get: (r) => r.p90 },
        { label: "calls", get: (r) => r.calls },
        { label: "$ / task", get: (r) => r.usd, fmt: (r) => `$${r.usd.toFixed(4)}` },
        { label: "reused", get: (r) => r.reused },
      ]}
    />
  );
}

export function ReplayTable({ rows }: { rows: { runtime: string; median: number; mean: number; p90: number }[] }) {
  return (
    <SortTable
      label="Replay runtimes"
      rows={rows}
      cols={[
        { label: "runtime", get: (r) => r.runtime },
        { label: "median", get: (r) => r.median },
        { label: "mean", get: (r) => r.mean },
        { label: "p90", get: (r) => r.p90 },
      ]}
    />
  );
}

export function ParallelTable({ rows }: { rows: { what: string; detail: string; seq: number; batch: number }[] }) {
  return (
    <SortTable
      label="Batching wall time"
      rows={rows}
      cols={[
        { label: "workload", get: (r) => r.what, wrap: true },
        { label: "detail", get: (r) => r.detail, wrap: true },
        { label: "sequential s", get: (r) => r.seq },
        { label: "batch s", get: (r) => r.batch },
        { label: "speedup", get: (r) => r.seq / r.batch, fmt: (r) => `${(r.seq / r.batch).toFixed(2)}×` },
      ]}
    />
  );
}

/* ───────── against the baselines ───────── */


export type Arm = Baseline;

const ARM_COLOR: Record<string, string> = { bu: "var(--muted)", nomap: "var(--muted)", atlasA: "var(--first)", atlasD: "var(--reuse)" };

export function ArmsChart({ arms }: { arms: Arm[] }) {
  const [ref, W] = useWidth<HTMLDivElement>(1180);
  const narrow = W < 640;
  const left = narrow ? 0 : 190;
  const rh = narrow ? 58 : 44;
  const H = rh * arms.length + 28;
  const lo = Math.log10(0.5);
  const hi = Math.log10(50);
  const x = (v: number) => left + ((Math.log10(Math.max(v, 0.5)) - lo) / (hi - lo)) * (W - left - 70);
  return (
    <div className="chart" ref={ref}>
      <svg viewBox={`0 0 ${W} ${H}`} height={H} role="group" aria-label="Median to p90 seconds per task for each arm">
        <Ticks ticks={[1, 3, 10, 30]} x={x} y={H - 6} h={rh * arms.length} w={W} fmt={(t) => `${t} s`} />
        {arms.map((a, i) => {
          const y = i * rh + (narrow ? 38 : rh / 2);
          const col = ARM_COLOR[a.arm] ?? "var(--muted)";
          return (
            <Tip
              key={a.arm}
              title={a.label}
              label={`${a.label}: pass ${a.pass} of ${a.total}, median ${a.median} seconds, mean ${a.mean} seconds, p90 ${a.p90} seconds, cost $${a.usd.toFixed(4)} per task, ${a.wrong} wrong answers.`}
              rows={[["pass", `${a.pass}/${a.total}`], ["median", `${a.median} s`], ["mean", `${a.mean} s`], ["p90", `${a.p90} s`], ["$ / task", `$${a.usd.toFixed(4)}`], ["wrong answers", a.wrong]]}
            >
              <rect x={0} y={i * rh} width={W} height={rh} fill="transparent" />
              <text x={0} y={narrow ? i * rh + 16 : y + 4} fill="var(--text)" fontSize={11.5}>
                {a.label}
              </text>
              <rect x={x(a.median)} y={y - 4} width={Math.max(0, x(a.p90) - x(a.median))} height={8} rx={4} fill={col} opacity={0.35} />
              <circle cx={x(a.median)} cy={y} r={7} fill={col} stroke="var(--surface)" strokeWidth={2} />
              <text x={x(a.median) + 8} y={y - 10} fill="var(--muted)" fontSize={10.5}>
                med {a.median} s
              </text>
              <text x={x(a.p90)} y={y + 17} textAnchor="end" fill="var(--muted)" fontSize={10.5}>
                p90 {a.p90} s
              </text>
            </Tip>
          );
        })}
      </svg>
    </div>
  );
}
