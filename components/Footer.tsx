import type { AtlasStats } from "@/lib/stats";

export function Footer({ stats }: { stats: AtlasStats }) {
  const sourceRoot = `https://github.com/advcode118/atlas-computer-use/blob/${stats.evidenceCommit}`;
  return (
    <footer className="border-t border-hairline py-10 lg:py-12">
      <div className="mx-auto max-w-[1160px] px-5 sm:px-8">
        <div className="flex flex-wrap items-baseline justify-between gap-3">
          <div className="inline-flex items-center gap-2.5 text-sm font-semibold text-warm-ink">
            <span aria-hidden="true" className="h-2 w-2 rounded-full bg-copper" />
            Atlas
          </div>
          <p className="font-data text-xs text-faint">Stats schema · {stats.schema}</p>
        </div>
        <nav aria-label="Project pages" className="mt-4 flex gap-4 text-sm text-stone">
          <a className="underline hover:text-warm-ink" href="/benchmarks">Live Benchmarks</a>
          <a className="underline hover:text-warm-ink" href="/clock">Clock</a>
          <a className="underline hover:text-warm-ink" href="/runs">Measured Runs</a>
        </nav>
        <details className="mt-5 rounded-xl border border-stage-border bg-surface px-4 py-3">
          <summary className="cursor-pointer font-data text-xs text-stone hover:text-warm-ink">
            Committed run logs and methods
          </summary>
          <ul className="mt-3 grid gap-x-6 gap-y-2 border-t border-stage-border pt-3 font-data text-[11px] leading-relaxed text-stone md:grid-cols-2">
            {stats.provenanceFiles.map((source) => (
              <li key={source}>
                <a className="break-all underline hover:text-warm-ink" href={`${sourceRoot}/${source}`}>
                  {source.split("/").at(-1)}
                </a>
              </li>
            ))}
          </ul>
        </details>
      </div>
    </footer>
  );
}
