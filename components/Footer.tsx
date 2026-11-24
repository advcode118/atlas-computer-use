import type { AtlasStats } from "@/lib/stats";

interface FooterProps {
  stats: AtlasStats;
}

export function Footer({ stats }: FooterProps) {
  return (
    <footer className="border-t border-hairline py-12 lg:py-16">
      <div className="mx-auto max-w-[1160px] px-5 sm:px-8">
        <div className="flex flex-wrap items-baseline justify-between gap-3">
          <div className="inline-flex items-center gap-2.5 text-sm font-semibold text-warm-ink">
            <span aria-hidden="true" className="h-2 w-2 rounded-full bg-copper" />
            Atlas · data provenance
          </div>
          <p className="font-data text-xs text-faint">
            Audited {stats.auditedAt} · {stats.schema}
          </p>
        </div>

        <div className="mt-6 border-t border-hairline pt-5">
          <h2 className="text-xs font-semibold text-stone">Provenance files and commits</h2>
          <ul className="mt-3 grid grid-cols-1 gap-x-6 gap-y-1.5 font-data text-[11px] leading-relaxed text-faint md:grid-cols-2">
            {stats.provenanceFiles.map((src) => (
              <li key={src} className="break-words">
                {src}
              </li>
            ))}
          </ul>
        </div>

        <div className="mt-5 border-t border-hairline pt-4 font-data text-[11px] leading-relaxed text-faint">
          <p>
            <span className="text-stone">Related PRs (as of {stats.prAsOf}):</span>{" "}
            Merged to main: {stats.mergedPrList.join(", ")} · Open:{" "}
            {stats.draftPrList.join(", ")}
            {stats.relatedPrs.some((p) => p.includes("#114"))
              ? " · Breadth check draft: PR #114"
              : ""}
          </p>
        </div>
      </div>
    </footer>
  );
}
