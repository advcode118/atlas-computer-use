import type { AtlasStats } from "@/lib/stats";
import { formatRatio, formatUsd } from "@/lib/format";

export function Disclosures({ stats }: { stats: AtlasStats }) {
  const { browserUse, repeat } = stats.hero;
  const breakEven = stats.headToHead.breakEven;
  const items: Array<{ heading: string; body: string }> = [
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
      heading: "API-cost break-even arithmetic",
      body: `${breakEven.formula}. In rounded display units: ceil((${formatUsd(breakEven.model_built_map_cost_per_task_usd, 4)} + ${formatUsd(breakEven.atlas_first_write_cost_usd, 4)} - ${formatUsd(breakEven.atlas_exact_repeat_cost_usd, 4)}) / (${formatUsd(breakEven.browser_use_cost_per_visit_usd, 4)} - ${formatUsd(breakEven.atlas_exact_repeat_cost_usd, 4)})) = ${breakEven.model_built_maps.visits} for historical model-built maps; replacing the map cost with $0 gives ${breakEven.zero_cost_automaps.visits}. The calculation uses unrounded committed-row means before rounding, allocates each site's historical map cost across its benchmark tasks (${formatUsd(breakEven.model_built_map_cost_total_usd, 4)} over ${breakEven.task_count} tasks), and counts the first write as visit 1.`,
    },
    {
      heading: "Break-even assumptions",
      body: "The historical spend uses the latest completed dev3_maps.jsonl row for each benchmark site; blocked or inactive maps contribute their recorded $0. The zero-cost scenario is evidenced by the checked-in code-only mapping rows and does not make a separate accuracy claim. It assumes browser-use pays its recorded mean API cost on every visit and Atlas pays the recorded exact-repeat mean after the first write. It excludes mapping wall time and is a suite-average API-cost calculation, not a latency or accuracy claim.",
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
