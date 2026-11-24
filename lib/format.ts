export function formatSeconds(value: number, decimals?: number): string {
  if (typeof decimals === "number") {
    return `${value.toFixed(decimals)} s`;
  }
  if (Number.isInteger(value)) {
    return `${value} s`;
  }
  const abs = Math.abs(value);
  if (abs < 10) {
    const fixed2 = value.toFixed(2);
    return fixed2.endsWith("0") ? `${value.toFixed(1)} s` : `${fixed2} s`;
  }
  return `${value.toFixed(1)} s`;
}

export function formatSecondsFixed(value: number, decimals: number): string {
  return `${value.toFixed(decimals)} s`;
}

export function formatDemoSeconds(value: number): string {
  // Under ten seconds keep up to two decimals (trailing zeros trimmed); otherwise one decimal.
  if (Math.abs(value) < 10) return `${Number(value.toFixed(2))} s`;
  return `${value.toFixed(1)} s`;
}

export function formatExactSeconds(value: number): string {
  return `${Number(value.toFixed(2))} s`;
}

export function formatRawSeconds(value: number): string {
  return `${value} s`;
}

export function formatExactUsd(value: number): string {
  if (value === 0) return "$0";
  return `$${value}`;
}

export function formatRatioX(value: number): string {
  return `${value}×`;
}

export function formatUsd(value: number, decimals?: number): string {
  if (value === 0) return "$0";
  if (typeof decimals === "number") {
    return `$${value.toFixed(decimals)}`;
  }
  if (Math.abs(value) < 0.1) {
    return `$${value.toFixed(4)}`;
  }
  return `$${value.toFixed(2)}`;
}

export function formatCalls(value: number): string {
  if (Number.isInteger(value)) {
    return value === 1 ? "1 call" : `${value} calls`;
  }
  return `${value.toFixed(2)} calls`;
}

export function formatCi(ci: readonly [number, number]): string {
  return `${ci[0]}–${ci[1]}%`;
}

export function formatRatio(pass: number, n: number): string {
  return `${pass}/${n}`;
}

export function leadingToken(text: string): string {
  const token = text.trim().split(/\s+/)[0];
  if (!token) {
    throw new Error(`Expected non-empty leading token in "${text}"`);
  }
  return token;
}

export function formatMultiplier(text: string): string {
  return leadingToken(text).replace(/x$/i, "×");
}

export function shortModelLabel(raw: string): string {
  const sonnetMatch = raw.match(/Sonnet\s+[\d.]+/i);
  if (sonnetMatch) return `Claude ${sonnetMatch[0]}`;
  const claudeSonnetMatch = raw.match(/claude-sonnet-([\d]+)-([\d]+)/i);
  if (claudeSonnetMatch) return `Claude Sonnet ${claudeSonnetMatch[1]}.${claudeSonnetMatch[2]}`;
  const solMatch = raw.match(/gpt-[\d.]+-sol/i);
  if (solMatch) return solMatch[0];
  if (raw.toLowerCase().includes("opus")) return "Claude Opus";
  return raw.split(/[,(]/)[0].trim();
}

export function cleanModelLabel(raw: string): string {
  // Flatten parenthetical qualifiers like "(both arms)" into comma-separated text so labels never nest parens.
  if (/claude-sonnet/i.test(raw)) {
    return shortModelLabel(raw);
  }
  if (/claude-opus/i.test(raw)) {
    return "Claude Opus";
  }
  return raw
    .replace(/\s*\(([^)]+)\)/g, ", $1")
    .replace(/\s+/g, " ")
    .trim();
}

export function cleanDateLabel(raw: string): string {
  // Avoid "Built ... (built ...)" repetition and flatten date notes cleanly.
  const m = raw.match(/^(\d{4}-\d{2}-\d{2})\s*\((?:built\s+)?([^)]+)\)$/i);
  if (m) {
    return `${m[1]}, ${m[2].trim()}`;
  }
  return raw.trim();
}

const SHORT_MONTHS = [
  "Jan",
  "Feb",
  "Mar",
  "Apr",
  "May",
  "Jun",
  "Jul",
  "Aug",
  "Sep",
  "Oct",
  "Nov",
  "Dec",
] as const;

export function formatShortDate(raw: string): string {
  const m = raw.match(/^(\d{4})-(\d{2})-(\d{2})/);
  if (!m) return raw.trim();
  const monthIdx = Number(m[2]) - 1;
  const day = Number(m[3]);
  const month = SHORT_MONTHS[monthIdx];
  if (!month || !Number.isFinite(day)) return raw.trim();
  return `${day} ${month}`;
}

export function shortenSha256(text: string): string {
  // Shorten any 64-hex-char SHA-256 digest to first 8 + last 7 characters.
  return text.replace(/\b([0-9a-f]{64})\b/gi, (hash) => `${hash.slice(0, 8)}…${hash.slice(-7)}`);
}

export function sanitizeSourcePath(raw: string): string {
  return raw.replace(/\/workspace\/[^/\s]+\//g, "").trim();
}
