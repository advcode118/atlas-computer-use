import { stats } from "@/lib/stats";
import { Hero } from "@/components/Hero";
import { HeadToHead } from "@/components/charts/HeadToHead";
import { ReplayBenchmark } from "@/components/ReplayBenchmark";
import { Architecture } from "@/components/Architecture";
import { Disclosures } from "@/components/Disclosures";
import { RailSection } from "@/components/Rail";
import { Footer } from "@/components/Footer";

export default function HomePage() {
  return (
    <main className="d8-page">
      <Hero hero={stats.hero} replay={stats.replay} />

      <HeadToHead data={stats.headToHead} />

      <ReplayBenchmark data={stats.replay} />

      <Architecture architecture={stats.architecture} />

      <RailSection id="method">
        <div className="max-w-[68ch]">
          <h2 className="d8-section-h2">Method and disclosures.</h2>
          <p className="mt-3 text-base text-stone">
            The figures come from checked-in run logs. The tuned head-to-head and the separate
            replay-only test answer different questions.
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
