import type { ReactNode } from "react";

interface ChartFrameProps {
  variant: "solid" | "dashed";
  title?: string;
  badge?: string;
  badgeTone?: "neutral" | "sage" | "copper";
  headerRight?: ReactNode;
  caption?: ReactNode;
  srTable?: ReactNode;
  children: ReactNode;
  className?: string;
}

export function ChartFrame({
  variant,
  title,
  badge,
  badgeTone = "neutral",
  headerRight,
  caption,
  srTable,
  children,
  className = "",
}: ChartFrameProps) {
  const stageClass = variant === "solid" ? "d8-stage" : "d8-stage-dashed";

  const badgeClass =
    badgeTone === "sage"
      ? "border border-sage/35 bg-surface text-sage"
      : badgeTone === "copper"
        ? "border border-copper/40 bg-surface text-copper-soft"
        : variant === "solid"
          ? "border border-stage-border bg-surface text-stone"
          : "border border-dashed border-stone/40 bg-surface text-stone";

  return (
    <figure className={`m-0 ${className}`}>
      <div className={stageClass}>
        {title || badge || headerRight ? (
          <div className="flex flex-wrap items-center justify-between gap-3 border-b border-stage-border px-5 py-4 sm:px-6">
            <div className="flex flex-wrap items-center gap-2.5">
              {title ? (
                <span className="text-[15px] font-semibold text-warm-ink">{title}</span>
              ) : null}
              {badge ? (
                <span
                  className={`font-data inline-flex items-center rounded-full px-2.5 py-1 text-[11px] leading-none ${badgeClass}`}
                >
                  {badge}
                </span>
              ) : null}
            </div>
            {headerRight ? <div>{headerRight}</div> : null}
          </div>
        ) : null}
        <div className="p-5 sm:p-6">{children}</div>
      </div>
      {caption ? (
        <figcaption className="mt-3 text-xs leading-relaxed text-faint">{caption}</figcaption>
      ) : null}
      {srTable ? <div className="sr-only">{srTable}</div> : null}
    </figure>
  );
}
