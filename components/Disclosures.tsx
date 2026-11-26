import type { AtlasStats } from "@/lib/stats";
import { formatRatio } from "@/lib/format";

export function Disclosures({ stats }: { stats: AtlasStats }) {
  const { browserUse, repeat } = stats.hero;
  const items = [
    {
      heading: "A tuned comparison, not a new-site test",
      body: `The dev3 head-to-head used ${browserUse.n} tasks Atlas was developed on. The team had already built the maps, so Atlas’s first-write time excludes crawling. There is no claim here about accuracy on unseen sites.`,
    },
    {
      heading: "Speed does not imply accuracy parity",
      body: `Atlas passed ${formatRatio(repeat.pass, repeat.n)} exact repeats versus ${formatRatio(browserUse.pass, browserUse.n)} for browser-use. Atlas accepted one answer the grader rejected. Both arms count site outages as misses.`,
    },
    {
      heading: "Timing and pricing",
      body: "Time is wall time and includes failures. Dollar figures are mean API cost per attempt from the recorded rows. Relative figures use the unrounded medians or mean costs; the table rounds those inputs for display.",
    },
    {
      heading: "Replay-only scope",
      body: "The replay test starts with saved scripts. It tells you how fast those scripts can run without a model, not how often a new request can be answered without one.",
    },
  ];
  return (
    <dl className="d8-stage grid grid-cols-1 gap-x-8 gap-y-5 p-5 sm:p-6 md:grid-cols-2">
      {items.map((item) => (
        <div key={item.heading} className="border-t border-stage-border pt-4 first:border-t-0 first:pt-0 md:border-t-0 md:pt-0">
          <dt className="text-sm font-semibold text-warm-ink">{item.heading}</dt>
          <dd className="mt-1.5 text-sm leading-relaxed text-faint">{item.body}</dd>
        </div>
      ))}
    </dl>
  );
}
