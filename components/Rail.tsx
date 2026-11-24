import type { ReactNode } from "react";

interface SectionShellProps {
  id?: string;
  first?: boolean;
  children: ReactNode;
}

export function RailSection({ id, first = false, children }: SectionShellProps) {
  return (
    <section
      id={id}
      className={
        first
          ? "pt-6 pb-16 sm:pt-8 lg:pb-24"
          : "border-t border-hairline py-16 lg:py-20"
      }
    >
      <div className="mx-auto max-w-[1160px] px-5 sm:px-8">{children}</div>
    </section>
  );
}
