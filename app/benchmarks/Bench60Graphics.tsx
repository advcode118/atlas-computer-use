/* How Atlas and Compass work: two plain-English lanes, no jargon, no clicking needed. */

const LANES = [
  {
    name: "Atlas",
    sub: "one website",
    color: "#e87a48",
    steps: [
      { title: "Learn the site", body: "First visit: look at the pages and write a small script for the task." },
      { title: "Check the answer", body: "A second model must find the answer word-for-word on the live page." },
      { title: "Replay", body: "Next time: rerun the saved script with no model, usually under a second." },
    ],
  },
  {
    name: "Compass",
    sub: "several websites",
    color: "#6ee7b7",
    steps: [
      { title: "Plan", body: "Split the task into one step per website." },
      { title: "Run Atlas on each", body: "Each website step is an Atlas task, so it gets faster on repeat too." },
      { title: "Combine safely", body: "Do date and price maths in code, refuse orders without approval, save the plan." },
    ],
  },
];

export function HowItWorks() {
  return (
    <div className="rounded-lg border border-stage-border bg-surface p-5 sm:p-6">
      <h3 className="text-lg font-semibold text-warm-ink">How they work</h3>
      <div className="mt-4 flex flex-col gap-5">
        {LANES.map((lane) => (
          <div key={lane.name}>
            <div className="font-mono text-xs font-semibold tracking-wide" style={{ color: lane.color }}>
              {lane.name.toUpperCase()} · {lane.sub.toUpperCase()}
            </div>
            <ol className="mt-2 flex flex-col gap-2">
              {lane.steps.map((s, i) => (
                <li key={s.title} className="flex gap-3 rounded border border-stage-border bg-[#100d0b] p-3">
                  <span
                    className="flex h-6 w-6 shrink-0 items-center justify-center rounded-full font-mono text-xs font-semibold text-[#100d0b]"
                    style={{ background: lane.color }}
                  >
                    {i + 1}
                  </span>
                  <span>
                    <span className="block text-sm font-semibold text-warm-ink">{s.title}</span>
                    <span className="block text-xs text-stone">{s.body}</span>
                  </span>
                </li>
              ))}
            </ol>
          </div>
        ))}
      </div>
    </div>
  );
}
