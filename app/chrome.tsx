import Link from "next/link";
import type { ReactNode } from "react";
import { EliToggle } from "./eli";
import { REPO, ROWS } from "@/data/atlas";

export function Mark() {
  return (
    <svg width="22" height="22" viewBox="0 0 22 22" aria-hidden="true">
      <path d="M4 17 11 5 18 14" fill="none" stroke="var(--muted)" strokeWidth="1.5" />
      <circle cx="4" cy="17" r="2.5" fill="var(--text)" />
      <circle cx="11" cy="5" r="2.5" fill="var(--text)" />
      <circle cx="18" cy="14" r="2.5" fill="var(--first)" />
    </svg>
  );
}

export function SiteHeader({ current }: { current: "home" | "evidence" }) {
  return (
    <header className="bar">
      <Link href="/" className="brand">
        <Mark />
        Atlas
      </Link>
      <nav className="nav" aria-label="Main">
        <Link href="/" aria-current={current === "home" ? "page" : undefined}>
          Scoreboard
        </Link>
        <Link href="/#new15">New sites</Link>
        <Link href="/evidence" aria-current={current === "evidence" ? "page" : undefined}>
          Evidence
        </Link>
        <a href={REPO}>GitHub</a>
        <EliToggle />
      </nav>
    </header>
  );
}

/** A plain-English note, shown only in ELI10 mode. */
export function Eli({ children }: { children: ReactNode }) {
  return (
    <aside className="eli">
      <span className="eli-tag">ELI10</span>
      <div>{children}</div>
    </aside>
  );
}

export function SiteFooter() {
  return (
    <footer className="foot lab">
      <span>
        Data: atlas/eval/results/{ROWS.source.sol}, {ROWS.source.n15}, {ROWS.source.bu}, {ROWS.source.nomap}, {ROWS.source.replay}, {ROWS.source.parallel},{" "}
        {ROWS.source.parallel_replay}, {ROWS.source.parallel_paid}, {ROWS.source.full_bench}, {ROWS.source.mapping}. Rebuild with python data/build_rows.py.
      </span>
      <a href={REPO}>source</a>
    </footer>
  );
}
