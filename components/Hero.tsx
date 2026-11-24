import type { ReactNode } from "react";
import type { AtlasStats, GrokBotComparisonData } from "@/lib/stats";
import { formatSecondsFixed } from "@/lib/format";
import { RailSection } from "./Rail";
import { HeroChart } from "./HeroChart";
import { KpiLedger } from "./KpiLedger";
import { ArmLabel } from "./ArmLabel";

interface HeroProps {
  hero: AtlasStats["hero"];
  comparison: GrokBotComparisonData;
}

export function Hero({ hero, comparison }: HeroProps) {
  const repeatTimePhrase = formatSecondsFixed(hero.repeatMedianS, 1).replace(/\s*s$/, " seconds");

  const navLinks: ReadonlyArray<{ href: string; label: ReactNode }> = [
    { href: "#benchmarks", label: "Head-to-head" },
    { href: "#safety", label: "Held-out accuracy" },
    {
      href: "#comparison",
      label: (
        <>
          <ArmLabel label={comparison.arms.baseline.label} /> vs{" "}
          <ArmLabel label={comparison.arms.atlas.label} />
        </>
      ),
    },
    { href: "#how-it-works", label: "How it works" },
    { href: "#method", label: "Method" },
  ];

  return (
    <RailSection id="top" first>
      <header className="mb-10 flex flex-wrap items-center justify-between gap-4 sm:mb-14">
        <a
          href="#top"
          className="inline-flex items-center gap-2.5 text-base font-semibold tracking-tight text-warm-ink"
        >
          <span aria-hidden="true" className="h-2.5 w-2.5 rounded-full bg-copper" />
          Atlas
        </a>
        <nav
          aria-label="Page sections"
          className="flex flex-wrap items-center gap-x-5 gap-y-1.5 text-[13px] text-stone"
        >
          {navLinks.map((item) => (
            <a
              key={item.href}
              href={item.href}
              className="transition-colors hover:text-warm-ink"
            >
              {item.label}
            </a>
          ))}
        </nav>
      </header>

      <div className="grid grid-cols-1 items-center gap-10 lg:grid-cols-[minmax(0,1fr)_410px] lg:gap-14">
        {/* Text first on mobile, right column on desktop */}
        <div className="order-1 lg:order-2">
          <h1 className="d8-hero-h1">
            Atlas answers a repeat question in {repeatTimePhrase}.
          </h1>
          <p className="mt-5 text-base leading-relaxed text-stone">
            It maps a website without an AI model, writes a verified script on the first visit, and
            replays it with zero model calls after that. When it cannot confirm an answer on the
            page, it says so instead of guessing.
          </p>
          <div className="mt-6 inline-flex items-center gap-2.5 rounded-full border border-stage-border bg-surface px-3.5 py-2 text-[13px] text-warm-ink/90">
            <span aria-hidden="true" className="h-2 w-2 shrink-0 rounded-full bg-sage" />
            <span>
              {hero.heldoutWrongTotal} wrong answer texts across {hero.heldoutTotalRuns} untuned
              held-out runs ({hero.h6PageCheckFail} wrong-page fails)
            </span>
          </div>
          <p className="mt-2.5 text-xs text-faint">
            Repeat speed vs browser-use: {hero.dev3N}-task benchmark ({hero.dev3Model}). Held-out
            safety: {hero.heldoutTotalSites} never-seen sites ({hero.r0Model}).
          </p>
        </div>

        {/* Chart stage second on mobile, left column on desktop */}
        <div className="order-2 min-w-0 lg:order-1">
          <HeroChart hero={hero} />
        </div>
      </div>

      <KpiLedger hero={hero} comparison={comparison} />
    </RailSection>
  );
}
