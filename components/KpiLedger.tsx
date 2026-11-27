import type { AtlasStats } from "@/lib/stats";
import { formatRatio, formatSecondsFixed } from "@/lib/format";

interface KpiLedgerProps {
  hero: AtlasStats["hero"];
  replay: AtlasStats["replay"];
}

export function KpiLedger({ hero, replay }: KpiLedgerProps) {
  const { repeat, browserUse } = hero;
  const warm = replay.configs.find((config) => config.id === "warm_http")!;
  const cells = [
    {
      href: "#benchmarks",
      color: "border-copper text-copper",
      value: hero.repeatVsBuSpeedup,
      label: "faster on repeats",
      detail: `Median vs. browser-use (${formatSecondsFixed(repeat.medianS, 1)} vs. ${formatSecondsFixed(browserUse.medianS, 1)}).`,
    },
    {
      href: "#benchmarks",
      color: "border-stage-border text-warm-ink",
      value: hero.repeatVsBuCostRatio,
      label: "lower API cost",
      detail: "Exact repeats vs. browser-use, averaged across all attempts.",
    },
    {
      href: "#benchmarks",
      color: "border-stage-border text-warm-ink",
      value: formatRatio(repeat.pass, repeat.n),
      label: "exact repeats passed",
      detail: `Tuned set; browser-use passed ${formatRatio(browserUse.pass, browserUse.n)}.`,
    },
    {
      href: "#replay",
      color: "border-sage text-sage",
      value: formatSecondsFixed(warm.median_s, 2),
      label: "zero-call replay median",
      detail: "Separate saved-script test with a warm browser and HTTP.",
    },
  ];

  return (
    <div className="mt-10 grid grid-cols-2 gap-x-5 gap-y-7 lg:mt-14 lg:grid-cols-4 lg:gap-x-6" aria-label="Key benchmark metrics">
      {cells.map((cell) => (
        <a key={cell.label} href={cell.href} className={`block border-t-2 pt-3.5 ${cell.color}`}>
          <div className="d8-kpi-val">{cell.value}</div>
          <p className="mt-1 text-sm font-medium text-warm-ink">{cell.label}</p>
          <p className="mt-1 text-xs leading-relaxed text-faint">{cell.detail}</p>
        </a>
      ))}
    </div>
  );
}
