import type { Metadata } from "next";
import { Bench60Client } from "./Bench60Client";
import { bench60Data } from "./bench60Types";

export const metadata: Metadata = {
  title: "Atlas Bench 60 — Atlas vs Compass vs Playwright MCP & Browser-Use",
  description:
    "Interactive 60-task, 240-run live benchmark across 9 complexity categories comparing Atlas Direct and Compass against Playwright MCP and Browser-Use on speed, accuracy, cost, and safety.",
};

export default function BenchmarksPage() {
  return <Bench60Client data={bench60Data} />;
}
