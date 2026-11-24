import type { AtlasStats, ModelComparisonData } from "@/lib/stats";
import {
  formatCalls,
  formatExactUsd,
  formatRatio,
  formatRatioX,
  formatRawSeconds,
  formatSecondsFixed,
} from "@/lib/format";

interface KpiLedgerProps {
  hero: AtlasStats["hero"];
  comparison: ModelComparisonData;
}

export function KpiLedger({ hero, comparison }: KpiLedgerProps) {
  const repeat = comparison.totals.exactRepeat;
  const { arms, ratios } = comparison;

  const cells: ReadonlyArray<{
    id: string;
    ruleClass: string;
    valClass: string;
    value: string;
    label: string;
    detail: string;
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
      value: formatRatioX(ratios.repeatSpeedupTotal),
      label: "faster on live repeats",
      detail: `${arms.atlas.short} vs ${arms.baseline.short.toLowerCase()} (${comparison.model}) across ${comparison.sites} live sites (${formatRawSeconds(repeat.atlas.totalWallS)} vs ${formatRawSeconds(repeat.baseline.totalWallS)} total; medians ${formatRawSeconds(repeat.atlas.medianWallS)} vs ${formatRawSeconds(repeat.baseline.medianWallS)}, ${formatRatioX(ratios.repeatSpeedupMedian)})`,
      href: "#comparison",
    },
    {
      id: "comparison-cost",
      ruleClass: "border-t-2 border-stage-border hover:border-copper",
      valClass: "text-warm-ink",
      value: formatRatioX(ratios.repeatCostRatioTotal),
      label: "cheaper on live repeats",
      detail: `${arms.atlas.short} vs ${arms.baseline.short.toLowerCase()}: ${formatExactUsd(repeat.atlas.totalUsd)} vs ${formatExactUsd(repeat.baseline.totalUsd)} API-equivalent total across ${comparison.sites} exact repeats (${formatCalls(repeat.atlas.modelCalls)} vs ${formatCalls(repeat.baseline.modelCalls)})`,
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
