interface HatchPatternProps {
  id: string;
}

export function AbstainHatchPattern({ id }: HatchPatternProps) {
  return (
    <pattern
      id={id}
      width="6"
      height="6"
      patternUnits="userSpaceOnUse"
      patternTransform="rotate(45)"
    >
      <rect width="6" height="6" fill="#16120F" />
      <line x1="0" y1="0" x2="0" y2="6" stroke="#8A8177" strokeWidth="1.5" />
    </pattern>
  );
}
