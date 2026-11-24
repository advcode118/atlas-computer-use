"use client";

import { useState } from "react";
import type { AtlasStats, HeadToHeadArm } from "@/lib/stats";
import { formatRatio, formatSecondsFixed, formatUsd } from "@/lib/format";

interface HeroChartProps {
  hero: AtlasStats["hero"];
}

type MetricKey = "time" | "cost" | "accuracy";

const METRICS: ReadonlyArray<{ key: MetricKey; label: string; unitHint: string; title: string }> = [
  {
    key: "time",
    label: "Time",
    unitHint: "median per task",
    title: "Time to a verified answer",
  },
  {
    key: "cost",
    label: "Cost",
    unitHint: "USD per task",
    title: "API cost per task",
  },
  {
    key: "accuracy",
    label: "Accuracy",
    unitHint: "verified correct",
    title: "Tasks answered correctly",
  },
];

export function HeroChart({ hero }: HeroChartProps) {
  const [metric, setMetric] = useState<MetricKey>("time");

  const rows: ReadonlyArray<{
    id: string;
    label: string;
    arm: HeadToHeadArm;
    isRepeat: boolean;
  }> = [
    { id: "first", label: "Atlas, first visit", arm: hero.firstVisit, isRepeat: false },
    { id: "bu", label: "browser-use", arm: hero.browserUse, isRepeat: false },
    { id: "repeat", label: "Atlas, repeat", arm: hero.repeat, isRepeat: true },
  ];

  const maxTime = Math.max(...rows.map((r) => r.arm.medianS));
  const maxCost = Math.max(...rows.map((r) => r.arm.usdPerTask));
  const currentMeta = METRICS.find((m) => m.key === metric) ?? METRICS[0];

  const barWidthPct = (arm: HeadToHeadArm): number => {
    if (metric === "time") return (arm.medianS / maxTime) * 100;
    if (metric === "cost") return (arm.usdPerTask / maxCost) * 100;
    return (arm.pass / arm.n) * 100;
  };

  const primaryValue = (arm: HeadToHeadArm): string => {
    if (metric === "time") return formatSecondsFixed(arm.medianS, 1);
    if (metric === "cost") return formatUsd(arm.usdPerTask, 4);
    return formatRatio(arm.pass, arm.n);
  };

  const showWinBadge = metric === "time" || metric === "cost";
  const winBadgeText = `${hero.repeatVsBuSpeedup} faster · ${hero.repeatVsBuCostRatio} cheaper`;

  return (
    <div className="d8-stage px-5 pt-5 pb-5 sm:px-7 sm:pt-6 sm:pb-5">
      <div className="mb-3 flex flex-wrap items-center justify-between gap-3">
        <div>
          <h2 className="text-[15px] font-semibold text-warm-ink">{currentMeta.title}</h2>
          <p className="font-data text-[11px] text-faint">{currentMeta.unitHint}</p>
        </div>

        <div
          role="group"
          aria-label="Choose hero chart metric"
          className="inline-flex rounded-full border border-stage-border bg-bg p-1"
        >
          {METRICS.map((item) => {
            const active = metric === item.key;
            return (
              <button
                key={item.key}
                type="button"
                aria-pressed={active}
                onClick={() => setMetric(item.key)}
                className={`rounded-full px-3 py-1 text-xs font-medium transition-colors ${
                  active
                    ? "bg-surface-2 text-warm-ink shadow-[inset_0_0_0_1px_rgba(244,239,232,0.16)]"
                    : "text-faint hover:text-stone"
                }`}
              >
                {item.label}
              </button>
            );
          })}
        </div>
      </div>

      <div>
        {rows.map((row) => {
          const widthPct = barWidthPct(row.arm);
          const valueStr = primaryValue(row.arm);
          return (
            <div
              key={row.id}
              className="border-t border-stage-border py-3.5 sm:grid sm:grid-cols-[126px_minmax(0,1fr)_76px] sm:items-center sm:gap-x-4 sm:gap-y-2"
            >
              {/* Mobile label + value header */}
              <div className="mb-2 flex items-baseline justify-between gap-2 sm:mb-0 sm:contents">
                <div
                  className={`text-sm ${
                    row.isRepeat ? "font-semibold text-copper" : "text-warm-ink/85"
                  }`}
                >
                  {row.label}
                </div>

                <div
                  className={`font-data text-right text-[15px] sm:order-3 ${
                    row.isRepeat ? "font-medium text-copper" : "text-warm-ink"
                  }`}
                >
                  {valueStr}
                </div>
              </div>

              {/* Track + animated bar */}
              <div className="relative flex h-[30px] items-center overflow-hidden rounded-full bg-bg/85 sm:order-2">
                <div
                  className={`d8-bar-fill h-full shrink-0 rounded-full ${
                    row.isRepeat ? "min-w-[28px] bg-copper" : "bg-baseline"
                  }`}
                  style={{ width: `${widthPct}%` }}
                  aria-hidden="true"
                />
                {row.isRepeat && showWinBadge ? (
                  <span className="ml-2.5 truncate pr-2 text-xs font-semibold text-copper-soft">
                    {winBadgeText}
                  </span>
                ) : null}
              </div>

              {/* Metadata line */}
              <div className="font-data mt-1.5 flex flex-wrap items-center gap-x-4 gap-y-0.5 text-[11px] text-faint sm:order-4 sm:col-span-2 sm:col-start-2 sm:mt-0">
                {metric !== "time" ? (
                  <span>median {formatSecondsFixed(row.arm.medianS, 1)}</span>
                ) : null}
                {metric !== "cost" ? (
                  <span>cost {formatUsd(row.arm.usdPerTask, 4)}</span>
                ) : null}
                {metric !== "accuracy" ? (
                  <span>correct {formatRatio(row.arm.pass, row.arm.n)}</span>
                ) : null}
                {row.arm.wrong > 0 ? (
                  <span className="text-wrong">
                    {row.arm.wrong} × wrong (fixed afterwards)
                  </span>
                ) : metric === "accuracy" ? (
                  <span className="text-sage">{row.arm.wrong} wrong</span>
                ) : null}
              </div>
            </div>
          );
        })}
      </div>

      <p className="mt-2.5 border-t border-stage-border pt-3 text-[11px] leading-relaxed text-faint">
        Tuned benchmark (dev3): same {hero.dev3N} tasks on {hero.dev3Sites} public sites,{" "}
        {hero.dev3Model}, same grader; medians per task. Atlas was tuned on this set. Site maps
        were built beforehand, so first-visit time excludes crawling; on unseen sites the first
        visit including the no-model map takes {formatSecondsFixed(hero.h6FirstVisitS, 2)} (median, heldout6).
      </p>
    </div>
  );
}
