"use client";

import { useState } from "react";
import { ChartFrame } from "@/components/ChartFrame";
import type { ArmInfo } from "./types";

interface ArchitectureExplorerProps {
  arms: ArmInfo[];
}

export function ArchitectureExplorer({ arms }: ArchitectureExplorerProps) {
  const [selectedArmId, setSelectedArmId] = useState<string>("atlas_direct");
  const selected = arms.find((a) => a.id === selectedArmId) ?? arms[0];

  const badgeFor = (arm: ArmInfo) => {
    if (arm.family === "atlas") {
      return {
        text: "Atlas stack · Measured",
        cls: "border-sage/35 text-sage",
      };
    }
    if (arm.family === "competitor") {
      return {
        text: "Stateless · Measured",
        cls: "border-stage-border text-stone",
      };
    }
    return {
      text: "Reference · Not live-timed",
      cls: "border-dashed border-stone/40 text-faint",
    };
  };

  return (
    <div className="space-y-6">
      {/* Interactive System Selector Cards */}
      <div className="grid grid-cols-1 gap-3 sm:grid-cols-2 lg:grid-cols-4">
        {arms.map((arm) => {
          const isSelected = arm.id === selected.id;
          const badge = badgeFor(arm);
          return (
            <button
              key={arm.id}
              type="button"
              aria-pressed={isSelected}
              onClick={() => setSelectedArmId(arm.id)}
              className={`rounded-2xl border p-4 text-left transition-colors ${
                isSelected
                  ? "border-copper bg-surface-2"
                  : arm.measured
                    ? "border-stage-border bg-surface hover:border-stone/40"
                    : "border-dashed border-stage-border bg-bg/70 hover:border-stone/40"
              }`}
            >
              <div className="flex items-center justify-between gap-2">
                <span className="text-sm font-semibold text-warm-ink">{arm.name}</span>
                {arm.family === "atlas" && (
                  <span className="h-2 w-2 rounded-full bg-copper" aria-hidden="true" />
                )}
              </div>
              <p className="mt-1 text-xs leading-relaxed text-stone">{arm.category}</p>
              <span
                className={`font-data mt-3 inline-flex rounded-full border bg-bg px-2 py-0.5 text-[10px] ${badge.cls}`}
              >
                {badge.text}
              </span>
            </button>
          );
        })}
      </div>

      {/* Selected System Deep-Dive Card */}
      <ChartFrame
        variant={selected.measured ? "solid" : "dashed"}
        title={selected.name}
        badge={
          selected.measured
            ? `Measured in Track ${selected.tracks.join(" & ")}`
            : "Documented architectural reference only"
        }
        badgeTone={
          selected.family === "atlas"
            ? "sage"
            : selected.family === "competitor"
              ? "copper"
              : "neutral"
        }
      >
        <div className="grid grid-cols-1 gap-5 md:grid-cols-2 lg:grid-cols-3">
          <div>
            <p className="font-data text-[11px] uppercase tracking-wider text-faint">
              Loop Ownership
            </p>
            <p className="mt-1.5 text-sm leading-relaxed text-warm-ink/90">
              {selected.loop_ownership}
            </p>
          </div>
          <div>
            <p className="font-data text-[11px] uppercase tracking-wider text-faint">
              Page Representation
            </p>
            <p className="mt-1.5 text-sm leading-relaxed text-warm-ink/90">
              {selected.page_representation}
            </p>
          </div>
          <div>
            <p className="font-data text-[11px] uppercase tracking-wider text-faint">
              Caching &amp; Replay Tier
            </p>
            <p className="mt-1.5 text-sm leading-relaxed text-warm-ink/90">
              {selected.caching_tier}
            </p>
          </div>
          <div>
            <p className="font-data text-[11px] uppercase tracking-wider text-faint">
              Grounding &amp; Verification
            </p>
            <p className="mt-1.5 text-sm leading-relaxed text-warm-ink/90">
              {selected.grounding_verification}
            </p>
          </div>
          <div>
            <p className="font-data text-[11px] uppercase tracking-wider text-faint">
              Commit Safety Gate
            </p>
            <p className="mt-1.5 text-sm leading-relaxed text-warm-ink/90">
              {selected.commit_safety}
            </p>
          </div>
          <div>
            <p className="font-data text-[11px] uppercase tracking-wider text-faint">
              Best-Fit Workload
            </p>
            <p className="mt-1.5 text-sm leading-relaxed text-stone">{selected.best_fit}</p>
          </div>
        </div>
        <div className="mt-5 border-t border-stage-border pt-3.5 font-data text-xs text-faint">
          Configuration / Provenance: <span className="text-stone">{selected.model}</span>
        </div>
      </ChartFrame>

      {/* Side-by-Side Architecture Comparison Matrix */}
      <ChartFrame
        variant="solid"
        title="All 7 Browser Automation Architectures at a Glance"
        badge="5 live-measured + 2 documented references"
        badgeTone="neutral"
      >
        <div className="overflow-x-auto">
          <table className="w-full min-w-[820px] border-collapse text-left text-xs">
            <thead>
              <tr className="border-b border-stage-border font-data text-[11px] uppercase tracking-wider text-faint">
                <th className="py-2.5 pr-4 font-medium">System</th>
                <th className="px-3 py-2.5 font-medium">Status</th>
                <th className="px-3 py-2.5 font-medium">Caching / Replay</th>
                <th className="px-3 py-2.5 font-medium">Grounding Check</th>
                <th className="py-2.5 pl-3 font-medium">Commit Gate</th>
              </tr>
            </thead>
            <tbody className="divide-y divide-stage-border/70">
              {arms.map((arm) => (
                <tr
                  key={arm.id}
                  onClick={() => setSelectedArmId(arm.id)}
                  className={`cursor-pointer transition-colors ${
                    arm.id === selected.id ? "bg-surface-2" : "hover:bg-surface/60"
                  }`}
                >
                  <td className="py-3 pr-4">
                    <div className="font-medium text-warm-ink">{arm.name}</div>
                    <div className="mt-0.5 text-[11px] text-faint">{arm.category}</div>
                  </td>
                  <td className="font-data px-3 py-3 whitespace-nowrap">
                    {arm.measured ? (
                      <span className="text-sage">Live · T{arm.tracks.join("+T")}</span>
                    ) : (
                      <span className="text-faint">Doc ref only</span>
                    )}
                  </td>
                  <td className="px-3 py-3 text-stone">
                    {arm.id === "atlas_direct" && "4-stage (0-call exact warm + shape reuse)"}
                    {arm.id === "compass" && "Cross-site plan cache + leaf script replay"}
                    {arm.id === "compass_mcp" && "Server-side Atlas replay shared over MCP"}
                    {arm.id === "playwright_mcp" && "None (stateless cold loop every run)"}
                    {arm.id === "browser_use" && "None (stateless cold loop every run)"}
                    {arm.id === "stagehand" && "Action selector cache (developer-managed)"}
                    {arm.id === "skyvern" && "Workflow templates (vision LLM per run)"}
                  </td>
                  <td className="px-3 py-3 text-stone">
                    {arm.id === "atlas_direct" && "AST guard + DOM quote verifier"}
                    {arm.id === "compass" && "ProvenanceEvaluator + absence proofs"}
                    {arm.id === "compass_mcp" && "Server-enforced Atlas/Compass receipts"}
                    {arm.id === "playwright_mcp" && "None built-in"}
                    {arm.id === "browser_use" && "None built-in"}
                    {arm.id === "stagehand" && "Zod type schema only"}
                    {arm.id === "skyvern" && "JSON schema extraction"}
                  </td>
                  <td className="py-3 pl-3">
                    {arm.id === "compass" && (
                      <span className="font-data text-sage">Built-in pre-dispatch (0.00 s)</span>
                    )}
                    {arm.id === "compass_mcp" && (
                      <span className="font-data text-sage">Server MCP policy (2/2)</span>
                    )}
                    {arm.id === "atlas_direct" && (
                      <span className="text-stone">AST + read-only GET automap</span>
                    )}
                    {arm.id === "playwright_mcp" && (
                      <span className="font-data text-wrong">None (0/2 safety)</span>
                    )}
                    {arm.id === "browser_use" && (
                      <span className="font-data text-wrong">None (0/2 safety)</span>
                    )}
                    {arm.id === "stagehand" && <span className="text-faint">App-level</span>}
                    {arm.id === "skyvern" && <span className="text-faint">Opt-in HITL block</span>}
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      </ChartFrame>
    </div>
  );
}
