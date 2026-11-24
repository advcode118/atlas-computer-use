import { Fragment } from "react";
import type { GrokBotComparisonData } from "@/lib/stats";

export function ArmLabel({
  label,
  className,
}: {
  label: string;
  className?: string;
}) {
  return (
    <span data-arm-label="" className={className}>
      {label}
    </span>
  );
}

export function SvgArmLabel({
  label,
  fill,
  fontSize,
  fontWeight,
}: {
  label: string;
  fill?: string;
  fontSize?: string;
  fontWeight?: string | number;
}) {
  return (
    <tspan data-arm-label="" fill={fill} fontSize={fontSize} fontWeight={fontWeight}>
      {label}
    </tspan>
  );
}

export function ArmText({
  text,
  arms,
  armClassName,
}: {
  text: string;
  arms: GrokBotComparisonData["arms"];
  armClassName?: string;
}) {
  const parts = text.split(/(\{baseline\}|\{atlas\})/g);
  return (
    <>
      {parts.map((part, idx) => {
        if (part === "{baseline}") {
          return <ArmLabel key={idx} label={arms.baseline.label} className={armClassName} />;
        }
        if (part === "{atlas}") {
          return <ArmLabel key={idx} label={arms.atlas.label} className={armClassName} />;
        }
        return <Fragment key={idx}>{part}</Fragment>;
      })}
    </>
  );
}
