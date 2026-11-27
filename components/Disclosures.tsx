import type { AtlasStats } from "@/lib/stats";
import { formatRatio, formatUsd } from "@/lib/format";

export function Disclosures({ stats }: { stats: AtlasStats }) {
  const { browserUse, repeat } = stats.hero;
  const breakEven = stats.headToHead.breakEven;
  const oneBuild = breakEven.model_built_maps;
  const allRecorded = breakEven.all_recorded_map_attempts;
  const zeroCost = breakEven.zero_cost_automaps;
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
      body: `${breakEven.formula}. In rounded display units for the one-build-per-site historical estimate: ceil((${formatUsd(oneBuild.map_cost_per_task_usd, 4)} + ${formatUsd(breakEven.atlas_first_write_cost_usd, 4)} - ${formatUsd(breakEven.atlas_exact_repeat_cost_usd, 4)}) / (${formatUsd(breakEven.browser_use_cost_per_visit_usd, 4)} - ${formatUsd(breakEven.atlas_exact_repeat_cost_usd, 4)})) = ${oneBuild.visits_per_task} visits per task. That estimate uses ${formatUsd(oneBuild.map_cost_total_usd, 4)} of latest completed model-built map spend across ${breakEven.site_count} sites, allocated over ${breakEven.task_count} benchmark tasks. Counting all ${allRecorded.recorded_attempts} recorded map attempts in dev3_maps.jsonl — ${allRecorded.recorded_attempts_with_cost} with recorded cost plus ${allRecorded.recorded_error_attempts} errors without cost, including earlier DemoQA and CommonMark rebuilds adding ${formatUsd(allRecorded.superseded_map_cost_total_usd, 4)} — gives ${formatUsd(allRecorded.map_cost_total_usd, 4)} and ${allRecorded.visits_per_task} visits per task. Replacing the map cost with $0 gives ${zeroCost.visits_per_task} visits per task. The calculation uses unrounded committed-row means before rounding and counts the first write as visit 1.`,
    },
    {
      heading: "Break-even assumptions",
      body: "The one-build-per-site historical spend uses the latest completed dev3_maps.jsonl row for each benchmark site; blocked or inactive maps contribute their recorded $0. The all-attempts figure is a sensitivity check that counts every recorded row in the file, including superseded rebuilds and error rows. The zero-cost figure is a projection assuming unchanged solve costs: the 8-site zero-model experiment verified $0 mapping spend, not a 40-task observed second-visit rerun, so it keeps the phase-A first-write cost and phase-D exact-repeat cost unchanged. It assumes browser-use pays its recorded mean API cost on every visit and Atlas pays the recorded exact-repeat mean after the first write. It excludes mapping wall time, makes no separate accuracy claim, and is a suite-average API-cost calculation, not a latency or accuracy claim.",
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
