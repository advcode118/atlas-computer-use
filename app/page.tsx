import type { Metadata } from "next";
import { Bench60Client } from "./benchmarks/Bench60Client";
import { bench60Data } from "./benchmarks/bench60Types";

export const metadata: Metadata = {
  title: "Atlas & Compass — Ask Once, Replay in Under a Second (Bench 60)",
  description:
    "Interactive 60-task, 240-run live benchmark across 9 complexity categories comparing Atlas Direct and Compass against Playwright MCP and Browser-Use on speed, accuracy, cost, and safety.",
};

export default function HomePage() {
  return <Bench60Client data={bench60Data} />;
}
