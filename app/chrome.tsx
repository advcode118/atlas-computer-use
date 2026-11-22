import type { ReactNode } from "react";
import { FOOTER, REPO } from "@/data/atlas";

const NAV = [
  { href: "/#pipeline", label: "pipeline" },
  { href: "/#measured", label: "measured" },
  { href: "/#heal", label: "heal" },
  { href: "/#honest", label: "where it loses" },
  { href: "/#log", label: "log" },
  { href: "/evidence", label: "evidence" },
];

export function Mark({ size = 20 }: { size?: number }) {
  return (
    <svg width={size} height={size} viewBox="0 0 20 20" aria-hidden="true">
      <path d="M6.2 12.4 8.4 7.2 M13.8 12.4 11.6 7.2" className="stroke-dim" strokeWidth="1.1" />
      <circle cx="10" cy="5" r="2.5" className="fill-neon" />
      <circle cx="4.5" cy="14.5" r="2.5" className="fill-neon" />
      <circle cx="15.5" cy="14.5" r="2.5" className="fill-pulse" />
    </svg>
  );
}

export function SiteHeader() {
  return (
    <header className="sticky top-0 z-20 border-b border-line bg-void/90 backdrop-blur-md">
      <div className="mx-auto flex max-w-6xl flex-wrap items-center gap-x-8 gap-y-3 px-5 py-4 sm:px-8">
        <a href="/" className="flex items-center gap-3">
          <Mark />
          <span className="font-display text-sm font-bold tracking-[0.28em] text-ink uppercase">
            Atlas
          </span>
          <span className="hidden font-mono text-[10px] tracking-[0.14em] text-dim sm:inline">
            site-map runtime
          </span>
        </a>
        <nav
          aria-label="On this page"
          className="order-3 flex w-full gap-5 overflow-x-auto font-mono text-[11px] tracking-[0.08em] text-dim sm:order-none sm:w-auto sm:flex-1"
        >
          {NAV.map((item) => (
            <a key={item.href} href={item.href} className="shrink-0 transition-colors hover:text-neon">
              {item.label}
            </a>
          ))}
        </nav>
        <a
          href={REPO}
          className="edge-neon ml-auto shrink-0 bg-neon/10 px-3.5 py-1.5 font-mono text-[11px] tracking-[0.1em] text-neon transition-colors hover:bg-neon/20"
        >
          github ↗
        </a>
      </div>
    </header>
  );
}

/* A map-legend device: node dot, connector line, label. */
export function SectionMark({ children, tone = "pulse" }: { children: ReactNode; tone?: "pulse" | "neon" | "flare" | "amber" }) {
  const color = {
    pulse: "bg-pulse shadow-[0_0_8px_rgba(57,225,255,0.9)]",
    neon: "bg-neon shadow-[0_0_8px_rgba(61,255,162,0.9)]",
    flare: "bg-flare shadow-[0_0_8px_rgba(255,84,112,0.9)]",
    amber: "bg-amber shadow-[0_0_8px_rgba(255,179,56,0.9)]",
  }[tone];
  const text = {
    pulse: "text-pulse",
    neon: "text-neon",
    flare: "text-flare",
    amber: "text-amber",
  }[tone];
  const rule = {
    pulse: "bg-pulse/40",
    neon: "bg-neon/40",
    flare: "bg-flare/40",
    amber: "bg-amber/40",
  }[tone];
  return (
    <p className={`flex items-center gap-3 font-mono text-[11px] tracking-[0.2em] ${text}`}>
      <span aria-hidden className={`inline-block size-1.5 shrink-0 rounded-full ${color}`} />
      <span aria-hidden className={`h-px w-8 shrink-0 ${rule}`} />
      {children}
    </p>
  );
}

export function SiteFooter() {
  return (
    <footer className="border-t border-line">
      <div className="mx-auto flex max-w-6xl flex-wrap items-center justify-between gap-x-8 gap-y-4 px-5 py-8 font-mono text-[11px] tracking-[0.06em] text-dim sm:px-8">
        <div className="flex items-center gap-3">
          <Mark size={16} />
          <span>
            atlas · prototype, local only · {FOOTER.date}
          </span>
        </div>
        <p className="max-w-xl leading-relaxed">{FOOTER.note}</p>
        <a href={REPO} className="shrink-0 text-pulse transition-colors hover:text-neon">
          github ↗
        </a>
      </div>
    </footer>
  );
}
