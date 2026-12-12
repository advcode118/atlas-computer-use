import type { Metadata } from "next";
import { Bench60Client } from "./benchmarks/Bench60Client";
import { bench60Data } from "./benchmarks/bench60Types";

export const metadata: Metadata = {
  title: "Atlas & Compass — Ask Once, Replay in Under a Second (Bench 60)",
  description:
    "60 live web tasks, 240 runs. Atlas (one website) and Compass (several websites) are each scored against Browser-Use and Playwright MCP on their own tasks for speed, accuracy, cost and safety.",
};

export default function HomePage() {
  return <Bench60Client data={bench60Data} />;
}
