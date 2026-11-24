import { stats } from "@/lib/stats";
import { Hero } from "@/components/Hero";
import { HeadToHead } from "@/components/charts/HeadToHead";
import { HeldoutSafety } from "@/components/charts/HeldoutSafety";
import { MapAndReplay } from "@/components/charts/MapAndReplay";
import { LiveDemo } from "@/components/LiveDemo";
import { Architecture } from "@/components/Architecture";
import { BreakEven } from "@/components/charts/BreakEven";
import { Disclosures } from "@/components/Disclosures";
import { RailSection } from "@/components/Rail";
import { Footer } from "@/components/Footer";

export default function HomePage() {
  return (
    <main className="d8-page">
      <Hero hero={stats.hero} />

      <HeadToHead data={stats.headToHead} />

      <HeldoutSafety data={stats.heldout5} heldout6={stats.heldout6} />

      <MapAndReplay
        mapping={stats.mapping}
        replay={stats.replayBench}
        heldout6={stats.heldout6}
        replayModel={stats.headToHead.model}
        nightlyScripts={stats.architecture.nightlyReplayScripts}
      />

      <LiveDemo demo={stats.liveDemo} />

      <Architecture architecture={stats.architecture} look={stats.lookFallback} />

      <RailSection id="method">
        <div className="max-w-[68ch]">
          <h2 className="d8-section-h2">
            When mapping pays for itself — and where Atlas stops.
          </h2>
          <p className="mt-3 text-base text-stone">
            The first visit to an unseen site pays a one-off crawl. After that, saved routes run
            faster and cheaper than starting from scratch — breaking even around task{" "}
            {stats.breakeven.costCrossingTask} on cost and task {stats.breakeven.timeCrossingTask}{" "}
            on wall time on Wolfram.
          </p>
        </div>

        <div className="mt-6 grid grid-cols-1 items-start gap-6 lg:grid-cols-12">
          <div className="min-w-0 lg:col-span-7">
            <BreakEven data={stats.breakeven} />
          </div>
          <div className="min-w-0 lg:col-span-5">
            <Disclosures stats={stats} />
          </div>
        </div>
      </RailSection>

      <Footer stats={stats} />
    </main>
  );
}
