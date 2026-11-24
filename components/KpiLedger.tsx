import type { ReactNode } from "react";
import type { AtlasStats, GrokBotComparisonData } from "@/lib/stats";
import {
  formatCalls,
  formatExactUsd,
  formatRatio,
  formatRatioX,
  formatRawSeconds,
  formatSecondsFixed,
} from "@/lib/format";
import { ArmLabel } from "./ArmLabel";

interface KpiLedgerProps {
  hero: AtlasStats["hero"];
  comparison: GrokBotComparisonData;
}

export function KpiLedger({ hero, comparison }: KpiLedgerProps) {
  const warm = comparison.totals.warmRepeat;
  const first = comparison.totals.firstVisit;
  const { arms, ratios } = comparison;
  const warmAtlasCalls = warm.atlas.modelCalls ?? 0;
  const warmAtlasUsd = warm.atlas.totalUsd ?? 0;
  const firstAtlasUsd = first.atlas.totalUsd ?? 0;
  const firstAtlasCalls = first.atlas.modelCalls ?? 0;

  const cells: ReadonlyArray<{
    id: string;
    ruleClass: string;
    valClass: string;
    value: string;
    label: string;
    detail: ReactNode;
    href?: string;
  }> = [
    {
      id: "speed",
      ruleClass: "border-t-2 border-copper",
      valClass: "text-copper",
      value: hero.repeatVsBuSpeedup,
      label: "faster on repeat",
      detail: `Repeat vs browser-use (${formatSecondsFixed(hero.repeatMedianS, 1)} vs ${formatSecondsFixed(hero.browserUse.medianS, 1)}) and ${hero.repeatVsBuCostRatio} cheaper`,
    },
    {
      id: "safety",
      ruleClass: "border-t-2 border-sage",
      valClass: "text-sage",
      value: `${hero.heldoutWrongTotal}`,
      label: "wrong answer texts",
      detail: `Untuned held-out runs across ${hero.heldoutTotalSites} unseen sites (${formatRatio(hero.h6Correct, hero.h6N)} and ${formatRatio(hero.r0Correct, hero.r0N)} passed; ${hero.h6PageCheckFail} wrong-page fails)`,
    },
    {
      id: "comparison-speed",
      ruleClass: "border-t-2 border-stage-border hover:border-copper",
      valClass: "text-warm-ink",
      value: formatRatioX(ratios.warmSpeedupTotal),
      label: "faster on warm repeats",
      detail: (
        <>
          <ArmLabel label={arms.atlas.label} /> vs <ArmLabel label={arms.baseline.label} /> across{" "}
          {comparison.sites} live sites ({formatRawSeconds(warm.atlas.totalWallS)} vs{" "}
          {formatRawSeconds(warm.baseline.totalWallS)} total; medians{" "}
          {formatRawSeconds(warm.atlas.medianWallS)} vs{" "}
          {formatRawSeconds(warm.baseline.medianWallS)}, {formatRatioX(ratios.warmSpeedupMedian)})
        </>
      ),
      href: "#comparison",
    },
    {
      id: "comparison-cost",
      ruleClass: "border-t-2 border-stage-border hover:border-copper",
      valClass: "text-warm-ink",
      value: `${formatExactUsd(warmAtlasUsd)} / ${warmAtlasCalls}`,
      label: "model calls on warm repeats",
      detail: (
        <>
          <ArmLabel label={arms.atlas.label} /> replays saved scripts at{" "}
          {formatExactUsd(warmAtlasUsd)} and {warmAtlasCalls} model calls; first-visit cost{" "}
          {formatExactUsd(firstAtlasUsd)} ({formatCalls(firstAtlasCalls)}).{" "}
          <ArmLabel label={arms.baseline.label} /> cost not reported.
        </>
      ),
      href: "#comparison",
    },
  ];

  return (
    <div
      className="mt-10 grid grid-cols-2 gap-x-5 gap-y-7 lg:mt-14 lg:grid-cols-4 lg:gap-x-6"
      aria-label="Key audited metrics"
    >
      {cells.map((cell) =>
        cell.href ? (
          <a
            key={cell.id}
            href={cell.href}
            className={`group block ${cell.ruleClass} pt-3.5 transition-colors`}
          >
            <div className={`d8-kpi-val ${cell.valClass} group-hover:text-copper`}>
              {cell.value}
            </div>
            <p className="mt-1 text-sm font-medium text-warm-ink">{cell.label}</p>
            <p className="mt-1 text-xs leading-relaxed text-faint">{cell.detail}</p>
          </a>
        ) : (
          <div key={cell.id} className={`${cell.ruleClass} pt-3.5`}>
            <div className={`d8-kpi-val ${cell.valClass}`}>{cell.value}</div>
            <p className="mt-1 text-sm font-medium text-warm-ink">{cell.label}</p>
            <p className="mt-1 text-xs leading-relaxed text-faint">{cell.detail}</p>
          </div>
        )
      )}
    </div>
  );
}
