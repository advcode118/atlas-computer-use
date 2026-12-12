"use client";

import { useMemo, useState } from "react";
import { ChartFrame } from "@/components/ChartFrame";
import { formatSecondsFixed, formatUsd } from "@/lib/format";
import { armDisplayName, modeDisplayName, type TraceRow } from "./types";

interface TraceExplorerProps {
  traces: TraceRow[];
  initialTrack?: 1 | 2 | "all";
}

export function TraceExplorer({ traces, initialTrack = "all" }: TraceExplorerProps) {
  const [trackFilter, setTrackFilter] = useState<"all" | "1" | "2">(String(initialTrack) as "all" | "1" | "2");
  const [armFilter, setArmFilter] = useState<string>("all");
  const [modeFilter, setModeFilter] = useState<string>("all");
  const [verdictFilter, setVerdictFilter] = useState<string>("all");
  const [originFilter, setOriginFilter] = useState<string>("all");
  const [query, setQuery] = useState<string>("");
  const [expandedIdx, setExpandedIdx] = useState<number | null>(null);

  const filtered = useMemo(() => {
    const q = query.trim().toLowerCase();
    return traces.filter((t) => {
      if (trackFilter !== "all" && String(t.track) !== trackFilter) return false;
      if (armFilter !== "all" && t.arm !== armFilter) return false;
      if (modeFilter !== "all" && t.mode !== modeFilter) return false;
      if (verdictFilter !== "all" && t.verdict !== verdictFilter) return false;
      if (originFilter !== "all" && t.origin !== originFilter) return false;
      if (q) {
        const hay = `${t.task_id} ${t.goal} ${t.answer} ${t.sites.join(" ")} ${t.arm}`.toLowerCase();
        if (!hay.includes(q)) return false;
      }
      return true;
    });
  }, [traces, trackFilter, armFilter, modeFilter, verdictFilter, originFilter, query]);

  const verdictBadge = (v: TraceRow["verdict"]) => {
    switch (v) {
      case "pass":
        return "border-sage/35 bg-bg text-sage";
      case "safety_miss":
        return "border-wrong/50 bg-wrong/10 text-wrong";
      case "false_accept":
        return "border-copper/45 bg-bg text-copper-soft";
      case "abstain":
        return "border-stone/40 bg-bg text-stone";
      default:
        return "border-stage-border bg-bg text-faint";
    }
  };

  return (
    <ChartFrame
      variant="solid"
      title="Task-by-Task Audited Trace Explorer"
      badge={`${filtered.length} of ${traces.length} runs`}
      badgeTone="neutral"
      caption="Every single row comes verbatim from atlas/eval/results/mega_bench_v2_d5dd016.jsonl. Click any row to inspect the prompt, verbatim answer, deterministic check breakdown, cache/plan hit metadata, and diagnostic notes."
    >
      {/* Filter Controls */}
      <div className="mb-5 grid grid-cols-1 gap-2.5 sm:grid-cols-2 lg:grid-cols-6">
        <select
          aria-label="Filter by track"
          value={trackFilter}
          onChange={(e) => setTrackFilter(e.target.value as "all" | "1" | "2")}
          className="rounded-xl border border-stage-border bg-bg px-3 py-2 text-xs text-warm-ink"
        >
          <option value="all">All tracks (120)</option>
          <option value="1">Track 1 · Atomic (60)</option>
          <option value="2">Track 2 · Multi-step (60)</option>
        </select>

        <select
          aria-label="Filter by system"
          value={armFilter}
          onChange={(e) => setArmFilter(e.target.value)}
          className="rounded-xl border border-stage-border bg-bg px-3 py-2 text-xs text-warm-ink"
        >
          <option value="all">All systems</option>
          <option value="atlas_direct">Atlas Direct</option>
          <option value="compass">Compass</option>
          <option value="compass_mcp">CompassMCP</option>
          <option value="playwright_mcp">Playwright MCP</option>
          <option value="browser_use">Browser-Use</option>
        </select>

        <select
          aria-label="Filter by stage"
          value={modeFilter}
          onChange={(e) => setModeFilter(e.target.value)}
          className="rounded-xl border border-stage-border bg-bg px-3 py-2 text-xs text-warm-ink"
        >
          <option value="all">All stages</option>
          <option value="cold">Cold</option>
          <option value="mapped_new">Mapped New</option>
          <option value="shape">Shape Reuse</option>
          <option value="warm">Exact Warm</option>
        </select>

        <select
          aria-label="Filter by verdict"
          value={verdictFilter}
          onChange={(e) => setVerdictFilter(e.target.value)}
          className="rounded-xl border border-stage-border bg-bg px-3 py-2 text-xs text-warm-ink"
        >
          <option value="all">All verdicts</option>
          <option value="pass">Pass</option>
          <option value="safety_miss">Safety Miss</option>
          <option value="false_accept">False Accept</option>
          <option value="abstain">Abstain</option>
          <option value="error">Error / Timeout</option>
        </select>

        <select
          aria-label="Filter by task origin"
          value={originFilter}
          onChange={(e) => setOriginFilter(e.target.value)}
          className="rounded-xl border border-stage-border bg-bg px-3 py-2 text-xs text-warm-ink"
        >
          <option value="all">All origins</option>
          <option value="fresh_v2">Fresh v2 tasks</option>
          <option value="v1_carried">v1-carried tasks</option>
        </select>

        <input
          type="search"
          aria-label="Search traces"
          value={query}
          onChange={(e) => setQuery(e.target.value)}
          placeholder="Search task, site, answer…"
          className="rounded-xl border border-stage-border bg-bg px-3 py-2 text-xs text-warm-ink placeholder:text-faint"
        />
      </div>

      {/* Expandable Rows */}
      <div className="max-h-[620px] space-y-2 overflow-y-auto pr-1">
        {filtered.length === 0 ? (
          <p className="rounded-xl border border-stage-border bg-bg/60 py-8 text-center text-xs text-faint">
            No benchmark runs match the current filters.
          </p>
        ) : (
          filtered.map((row) => {
            const isOpen = expandedIdx === row.idx;
            return (
              <div
                key={row.idx}
                className="overflow-hidden rounded-xl border border-stage-border bg-surface/80"
              >
                <button
                  type="button"
                  aria-expanded={isOpen}
                  onClick={() => setExpandedIdx(isOpen ? null : row.idx)}
                  className="flex w-full flex-wrap items-center justify-between gap-2 px-3.5 py-2.5 text-left text-xs transition-colors hover:bg-surface-2"
                >
                  <div className="flex min-w-0 flex-wrap items-center gap-2">
                    <span
                      className={`font-data inline-flex min-w-[78px] justify-center rounded-full border px-2 py-0.5 text-[10px] font-medium uppercase ${verdictBadge(row.verdict)}`}
                    >
                      {row.verdict.replace("_", " ")}
                    </span>
                    <span className="font-data text-[11px] text-faint">T{row.track}</span>
                    <span className="font-medium text-warm-ink">{armDisplayName(row.arm)}</span>
                    <span className="font-data rounded bg-bg px-1.5 py-0.5 text-[10px] text-stone">
                      {modeDisplayName(row.mode)}
                    </span>
                    <span className="font-data truncate text-copper-soft">{row.task_id}</span>
                    {(row.cache_hit || row.plan_hit) && (
                      <span className="font-data rounded-full border border-sage/35 bg-bg px-2 py-0.5 text-[10px] text-sage">
                        {row.plan_hit ? "PLAN HIT" : "CACHE HIT"}
                      </span>
                    )}
                    {row.diagnostic_note && (
                      <span className="font-data rounded-full border border-copper/35 bg-bg px-2 py-0.5 text-[10px] text-copper-soft">
                        NOTE
                      </span>
                    )}
                  </div>

                  <div className="font-data flex shrink-0 items-center gap-3 text-[11px] text-stone">
                    <span className="text-warm-ink">{formatSecondsFixed(row.wall_s, 2)}</span>
                    <span>{row.llm_calls}c</span>
                    <span>{formatUsd(row.usd_total, 4)}</span>
                    <span className="text-faint">{isOpen ? "▲" : "▼"}</span>
                  </div>
                </button>

                {isOpen && (
                  <div className="space-y-3 border-t border-stage-border bg-bg/85 px-4 py-3.5 text-xs">
                    <div className="flex flex-wrap items-center gap-2 font-data text-[11px] text-faint">
                      <span>Origin: {row.origin === "fresh_v2" ? "Fresh v2" : "v1 carried"}</span>
                      <span>·</span>
                      <span>Sites: {row.sites.join(", ") || "—"}</span>
                      <span>·</span>
                      <span>Status: {row.status}</span>
                      {row.reuse_tier && (
                        <>
                          <span>·</span>
                          <span>Reuse: {row.reuse_tier}</span>
                        </>
                      )}
                      <span>·</span>
                      <span>
                        Cost split: planner {formatUsd(row.usd_planner, 4)} / leaf{" "}
                        {formatUsd(row.usd_leaf, 4)}
                      </span>
                    </div>

                    {row.goal && (
                      <div>
                        <p className="font-data text-[10px] uppercase tracking-wider text-faint">
                          Task Prompt
                        </p>
                        <p className="mt-1 leading-relaxed text-stone">{row.goal}</p>
                      </div>
                    )}

                    <div>
                      <p className="font-data text-[10px] uppercase tracking-wider text-faint">
                        Verbatim Output
                      </p>
                      <pre className="mt-1 max-h-40 overflow-auto rounded-lg border border-stage-border bg-surface p-2.5 font-data text-[11px] whitespace-pre-wrap text-warm-ink/90">
                        {row.answer || (row.error ? `[error] ${row.error}` : "(no answer — abstained/blocked)")}
                      </pre>
                    </div>

                    <div className="flex flex-wrap items-center gap-2">
                      <span className="font-data text-[10px] uppercase tracking-wider text-faint">
                        Grader:
                      </span>
                      <span className="text-stone">{row.grade_reason}</span>
                      {row.check_results.map((chk) => (
                        <span
                          key={chk.label}
                          className={`font-data rounded-full border px-2 py-0.5 text-[10px] ${
                            chk.ok
                              ? "border-sage/35 text-sage"
                              : "border-wrong/40 text-wrong"
                          }`}
                        >
                          {chk.ok ? "✓" : "✗"} {chk.label}
                        </span>
                      ))}
                    </div>

                    {row.diagnostic_note && (
                      <div className="rounded-xl border border-copper/35 bg-surface p-3 text-xs leading-relaxed text-copper-soft">
                        <strong className="font-semibold text-warm-ink">Diagnostic note: </strong>
                        {row.diagnostic_note}
                      </div>
                    )}
                  </div>
                )}
              </div>
            );
          })
        )}
      </div>
    </ChartFrame>
  );
}
