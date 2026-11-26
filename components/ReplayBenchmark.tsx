import type { AtlasStats } from "@/lib/stats";
import { formatSecondsFixed } from "@/lib/format";
import { RailSection } from "./Rail";

export function ReplayBenchmark({ data }: { data: AtlasStats["replay"] }) {
  const fastest = data.configs.find((config) => config.id === "warm_http")!;

  return (
    <RailSection id="replay">
      <div className="max-w-[68ch]">
        <h2 className="d8-section-h2">What happens when the script is already saved?</h2>
        <p className="mt-3 text-base text-stone">
          In a separate dev3 replay test, a warm browser with HTTP replay reached a median of{" "}
          {formatSecondsFixed(fastest.median_s, 2)} using {data.model_calls} model calls.
          {" "}{fastest.http_rows} attempts ran over HTTP without a browser.
        </p>
      </div>
      <div className="d8-stage mt-6 p-4 sm:p-6">
        <ul className="grid gap-3 sm:grid-cols-2 lg:grid-cols-4">
          {data.configs.map((config) => (
            <li key={config.id} data-replay-config={config.id} className="min-w-0 rounded-xl border border-stage-border px-4 py-4">
              <h3 className="text-sm font-semibold text-warm-ink">{config.config}</h3>
              <p className={`d8-kpi-val mt-4 ${config.id === fastest.id ? "text-copper" : "text-warm-ink"}`}>
                {formatSecondsFixed(config.median_s, 2)}
              </p>
              <p className="mt-1 text-xs text-stone">median</p>
              <p className="mt-3 font-data text-xs leading-relaxed text-faint">
                Mean {formatSecondsFixed(config.mean_s, 2)} · p90 {formatSecondsFixed(config.p90_s, 2)}
              </p>
              <p className="mt-1 text-xs text-stone">
                {config.pass} completed replays passed · {config.needs_model} needed a model
              </p>
            </li>
          ))}
        </ul>
        <p className="mt-4 border-t border-stage-border pt-4 text-sm text-faint">
          Timing and pass rates include completed zero-call replays only. Attempts that needed a
          model were recorded but not completed.
        </p>
      </div>
    </RailSection>
  );
}
