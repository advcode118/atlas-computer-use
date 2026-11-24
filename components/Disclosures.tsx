import type { AtlasStats } from "@/lib/stats";
import { formatRatio, formatSecondsFixed } from "@/lib/format";

interface DisclosuresProps {
  stats: AtlasStats;
}

export function Disclosures({ stats }: DisclosuresProps) {
  const armBu = stats.headToHead.arms[0];
  const armA = stats.headToHead.arms[1];
  const wah = stats.wrongAnswerHistory;
  const h6 = stats.heldout6;

  const openPrClause = stats.openDraftNote.startsWith("#")
    ? `Open PR ${stats.openDraftNote}`
    : `Open PR ${stats.draftPrList.join(", ")}: ${stats.openDraftNote}`;

  const items: ReadonlyArray<{ heading: string; body: string }> = [
    {
      heading: "No first-visit speed win",
      body: `On first sight Atlas is slightly slower (${formatSecondsFixed(armA.medianS, 1)} vs ${formatSecondsFixed(armBu.medianS, 1)}) and one task behind (${formatRatio(armA.pass, armA.n)} vs ${formatRatio(armBu.pass, armBu.n)}). The payoff starts on repeat visits.`,
    },
    {
      heading: "Bot walls",
      body: "adaic.org and linux.die.net block Atlas's headless browser; browser-use got through.",
    },
    {
      heading: "False accepts on heldout6",
      body: `${h6.falseAccept} of ${h6.n} tasks on heldout6 were false accepts: Atlas marked them verified and the answer text matched the label (${formatRatio(h6.labelExact, h6.n)} matched the label text), but Atlas ended on a different page than the frozen grader requires, so all ${h6.falseAccept} are counted as failures.`,
    },
    {
      heading: "Wrong answers, disclosed",
      body: `${wah.totalBeforeFixes} wrong answers before fixes — ${wah.mongodbRows} answer-span errors on MongoDB docs, ${wah.sharedScriptPatchRows} from a shared-script bug (heldout5 r7), and ${wah.esoFalseAcceptRows} false accept on dev3 (ESO). All were fixed afterwards; 0 wrong answers since.`,
    },
    {
      heading: "Pricing and billing",
      body: "Dollar figures are API-equivalent list prices from run ledgers. Claude runs were billed to a Claude Code subscription.",
    },
    {
      heading: "Code status",
      body: `As of ${stats.prAsOf}, the core fixes are merged to main (PRs ${stats.mergedPrList.join(", ")}). ${openPrClause} The second held-out test (heldout6) also ran on that code (${stats.heldout6.code}).`,
    },
    {
      heading: "Held-out sets",
      body: `Second held-out test (heldout6, ${h6.shortDate}, ${h6.model}) is complete: ${formatRatio(h6.graderPass, h6.n)} (${h6.pct}%) right across ${h6.sites} unseen sites, ${h6.wrong} wrong, ${h6.abstain} abstained, ${h6.pageCheckFail} page-check fails (${formatRatio(h6.sitesAllVariantsPassed, h6.sites)} sites passed every variant). An older set (heldout4) stays sealed.`,
    },
    {
      heading: "Sample sizes",
      body: `Small sample sizes (${stats.lookFallback.n}–${stats.heldout5.rounds[0].n} rows), one run per configuration; 95% confidence intervals are shown where computed.`,
    },
    {
      heading: "Nightly replay check",
      body: `A nightly job replays ${stats.architecture.nightlyReplayScripts} saved scripts with 0 model calls to catch live site drift.`,
    },
  ];

  return (
    <div className="d8-stage p-5 sm:p-6">
      <div className="border-b border-stage-border pb-3">
        <h3 className="text-[15px] font-semibold text-warm-ink">Limits and disclosures</h3>
      </div>
      <dl className="divide-y divide-stage-border">
        {items.map((item) => (
          <div key={item.heading} className="py-3.5 first:pt-4 last:pb-0">
            <dt className="text-xs font-semibold text-warm-ink">{item.heading}</dt>
            <dd className="mt-1 ml-0 text-xs leading-relaxed text-faint">{item.body}</dd>
          </div>
        ))}
      </dl>
    </div>
  );
}
