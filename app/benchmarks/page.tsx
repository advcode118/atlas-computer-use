import type { Metadata } from "next";
import { MegaBenchClient } from "./MegaBenchClient";
import { megaBenchData } from "./types";

export const metadata: Metadata = {
  title: "Atlas Mega Bench v2 — Live Browser Automation Benchmarks",
  description:
    "Interactive 120-run live benchmark comparing Atlas Direct, Compass, and CompassMCP against Playwright MCP and Browser-Use across speed, cost, 4-stage reuse, and commit-safety gates.",
};

export default function BenchmarksPage() {
  return <MegaBenchClient data={megaBenchData} />;
}
