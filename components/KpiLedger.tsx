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
      id: "mapping",
      ruleClass: "border-t-2 border-stage-border",
      valClass: "text-warm-ink",
      value: formatUsd(hero.demo5Usd),
      label: "to map a site",
      detail: `Deterministic crawl across ${hero.demo5Pages} pages on ${hero.demo5Sites} live sites with ${hero.demo5ModelCalls} model calls`,
    },
    {
      id: "replay",
      ruleClass: "border-t-2 border-stage-border",
      valClass: "text-warm-ink",
      value: formatSecondsFixed(hero.replayBestMedianS, 2),
      label: "zero-call replay",
      detail: `Median across ${hero.replayRows}/${hero.replayRows} warm-browser & HTTP replays (${formatSecondsFixed(hero.h6WarmZeroCallMedianS, 3)} on unseen held-out repeats)`,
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
