import { stats } from "@/lib/stats";
import { Hero } from "@/components/Hero";
import { HeadToHead } from "@/components/charts/HeadToHead";
import { HeldoutSafety } from "@/components/charts/HeldoutSafety";
import { LiveDemo } from "@/components/LiveDemo";
import { HybridWarmDemo } from "@/components/HybridWarmDemo";
import { MapAndReplay } from "@/components/charts/MapAndReplay";
import { Architecture } from "@/components/Architecture";
import { Disclosures } from "@/components/Disclosures";
import { RailSection } from "@/components/Rail";
import { Footer } from "@/components/Footer";

export default function HomePage() {
  return (
    <main className="d8-page">
      <Hero hero={stats.hero} />

      <HeadToHead data={stats.headToHead} />

      <HeldoutSafety data={stats.heldout5} heldout6={stats.heldout6} />

      <LiveDemo
        demo={stats.liveDemo}
        comparison={stats.agentComparison}
      />

      <HybridWarmDemo hybrid={stats.hybridWarmDemo} />

      <MapAndReplay
        mapping={stats.mapping}
        replay={stats.replayBench}
        heldout6={stats.heldout6}
        nightlyScripts={stats.architecture.nightlyReplayScripts}
      />

      <Architecture architecture={stats.architecture} look={stats.lookFallback} />

      <RailSection id="method">
        <div className="max-w-[68ch]">
          <h2 className="d8-section-h2">Method and disclosures.</h2>
          <p className="mt-3 text-base text-stone">
            Every number on this page is checked automatically against the audited{" "}
            <span className="font-data text-sm text-warm-ink">data/stats.json</span>, with tuned and
            held-out evaluations kept separate.
          </p>
        </div>

        <div className="mt-6">
          <Disclosures stats={stats} />
        </div>
      </RailSection>

      <Footer stats={stats} />
    </main>
  );
}
