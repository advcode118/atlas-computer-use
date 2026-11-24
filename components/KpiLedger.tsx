import type { AtlasStats } from "@/lib/stats";
import { formatRatio, formatSecondsFixed, formatUsd } from "@/lib/format";

interface KpiLedgerProps {
  hero: AtlasStats["hero"];
}

export function KpiLedger({ hero }: KpiLedgerProps) {
  const cells = [
    {
      id: "speed",
      ruleClass: "border-t-2 border-copper",
      valClass: "text-copper",
      value: hero.repeatVsBuSpeedup,
      label: "faster on repeat",
      detail: `Atlas repeat vs browser-use (${hero.repeatVsBuCostRatio} cheaper), tuned dev3 medians`,
    },
    {
      id: "safety",
      ruleClass: "border-t-2 border-sage",
      valClass: "text-sage",
      value: `${hero.heldoutWrongTotal}`,
      label: "wrong answers",
      detail: `Held-out first runs: ${formatRatio(hero.r0Correct, hero.r0N)} and ${formatRatio(hero.h6Correct, hero.h6N)} right; misses were abstains or page-check fails`,
    },
    {
      id: "mapping",
      ruleClass: "border-t-2 border-stage-border",
      valClass: "text-warm-ink",
      value: formatUsd(hero.demo5Usd),
      label: "to map a site",
      detail: `Deterministic crawl across ${hero.demo5Pages} pages on ${hero.demo5Sites} sites, ${hero.demo5ModelCalls} model calls`,
    },
    {
      id: "wolfram",
      ruleClass: "border-t-2 border-stage-border",
      valClass: "text-warm-ink",
      value: formatSecondsFixed(hero.wolframAtlasMedianS, 1),
      label: `vs ${formatSecondsFixed(hero.wolframBaselineMedianS, 1)}`,
      detail: `Same ${hero.wolframNTasks} Wolfram tasks, saved script vs no map (${hero.wolframBothCorrect})`,
    },
  ];

  return (
    <div
      className="mt-10 grid grid-cols-2 gap-x-5 gap-y-7 lg:mt-14 lg:grid-cols-4 lg:gap-x-6"
      aria-label="Key audited metrics"
    >
      {cells.map((cell) => (
        <div key={cell.id} className={`${cell.ruleClass} pt-3.5`}>
          <div className={`d8-kpi-val ${cell.valClass}`}>{cell.value}</div>
          <p className="mt-1 text-sm font-medium text-warm-ink">{cell.label}</p>
          <p className="mt-1 text-xs leading-relaxed text-faint">{cell.detail}</p>
        </div>
      ))}
    </div>
  );
}
