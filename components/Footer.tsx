import type { AtlasStats } from "@/lib/stats";

interface FooterProps {
  stats: AtlasStats;
}

export function Footer({ stats }: FooterProps) {
  return (
    <footer className="border-t border-hairline py-10 lg:py-12">
      <div className="mx-auto max-w-[1160px] px-5 sm:px-8">
        <div className="flex flex-wrap items-baseline justify-between gap-3">
          <div className="inline-flex items-center gap-2.5 text-sm font-semibold text-warm-ink">
            <span aria-hidden="true" className="h-2 w-2 rounded-full bg-copper" />
            Atlas
          </div>
          <p className="font-data text-xs text-faint">
            Audited stats schema · {stats.schema}
          </p>
        </div>

        <details className="mt-5 rounded-xl border border-stage-border bg-surface px-4 py-3">
          <summary className="cursor-pointer font-data text-xs text-stone select-none hover:text-warm-ink">
            Data provenance &amp; audit files ({stats.provenanceFiles.length} files)
          </summary>
          <ul className="mt-3 grid grid-cols-1 gap-x-6 gap-y-1.5 border-t border-stage-border pt-3 font-data text-[11px] leading-relaxed text-faint md:grid-cols-2">
            {stats.provenanceFiles.map((src) => (
              <li key={src} className="break-words">
                {src}
              </li>
            ))}
          </ul>
          <p className="mt-3 border-t border-stage-border pt-3 font-data text-[11px] leading-relaxed text-faint">
            <span className="text-stone">Related PRs (as of {stats.prAsOf}):</span> Merged to main:{" "}
            {stats.mergedPrList.join(", ")} · Open: {stats.draftPrList.join(", ")}
          </p>
        </details>
      </div>
    </footer>
  );
}
