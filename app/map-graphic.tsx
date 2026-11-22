/**
 * The hero graphic: what a map actually is.
 * Two mapped sites as node graphs — page templates, connectors, a JSON
 * endpoint under the page — plus one broken template healing into v4.
 * Pure SVG, no client JS.
 */

type Tone = "neon" | "pulse" | "flare" | "dim";

const TONE: Record<Tone, { rect: string; text: string; glow: string }> = {
  neon: {
    rect: "fill-[#07231a] stroke-neon",
    text: "fill-neon",
    glow: "drop-shadow(0 0 7px rgba(61,255,162,0.55))",
  },
  pulse: {
    rect: "fill-[#062330] stroke-pulse",
    text: "fill-pulse",
    glow: "drop-shadow(0 0 7px rgba(57,225,255,0.5))",
  },
  flare: {
    rect: "fill-[#240a12] stroke-flare",
    text: "fill-flare",
    glow: "drop-shadow(0 0 8px rgba(255,84,112,0.55))",
  },
  dim: {
    rect: "fill-panel stroke-line",
    text: "fill-dim",
    glow: "none",
  },
};

function Node({
  x,
  y,
  w,
  label,
  tone,
  breathe,
}: {
  x: number;
  y: number;
  w: number;
  label: string;
  tone: Tone;
  breathe?: boolean;
}) {
  return (
    <g style={{ filter: TONE[tone].glow }} className={breathe ? "breathe" : undefined}>
      <rect x={x} y={y} width={w} height={30} rx={5} strokeWidth={1.2} className={TONE[tone].rect} />
      <text x={x + w / 2} y={y + 19} textAnchor="middle" fontSize={10.5} className={TONE[tone].text}>
        {label}
      </text>
    </g>
  );
}

function Edge({
  d,
  tone = "dim",
  marker,
}: {
  d: string;
  tone?: "dim" | "pulse";
  marker: string;
}) {
  return (
    <path
      d={d}
      fill="none"
      strokeWidth={1.1}
      markerEnd={`url(#${marker})`}
      className={tone === "pulse" ? "stroke-pulse/70" : "stroke-dim"}
    />
  );
}

export function MapGraphic() {
  return (
    <svg
      viewBox="0 0 600 468"
      role="img"
      aria-label="A stylised Atlas map: page templates as glowing nodes joined by connectors, a JSON endpoint under a Wikipedia search page, and a broken template re-mapped into version 4."
      className="h-auto w-full"
    >
      <defs>
        <marker id="arr" viewBox="0 0 8 8" refX="7" refY="4" markerWidth="5.5" markerHeight="5.5" orient="auto-start-reverse">
          <path d="M0 0 L8 4 L0 8 z" className="fill-dim" />
        </marker>
        <marker id="arrPulse" viewBox="0 0 8 8" refX="7" refY="4" markerWidth="5.5" markerHeight="5.5" orient="auto-start-reverse">
          <path d="M0 0 L8 4 L0 8 z" className="fill-pulse" />
        </marker>
        <marker id="arrNeon" viewBox="0 0 8 8" refX="7" refY="4" markerWidth="5.5" markerHeight="5.5" orient="auto-start-reverse">
          <path d="M0 0 L8 4 L0 8 z" className="fill-neon" />
        </marker>
      </defs>

      <g className="font-mono">
        {/* ── books.toscrape.com ── */}
        <rect x={16} y={52} width={268} height={156} rx={8} fill="none" strokeDasharray="4 6" className="stroke-line" />
        <text x={28} y={44} fontSize={10} className="fill-dim">
          books.toscrape.com
        </text>
        <text x={284} y={44} textAnchor="end" fontSize={10} className="fill-dim">
          v3 → v4
        </text>

        <Node x={40} y={96} w={104} label="catalogue" tone="neon" />
        <Edge d="M 144 111 L 160 111" marker="arr" />
        <Node x={162} y={96} w={112} label="book_detail" tone="flare" />
        <text x={274} y={90} textAnchor="end" fontSize={8.5} className="fill-flare">
          broken · v3
        </text>

        {/* heal edge: only the broken template re-maps */}
        <path
          d="M 218 126 L 218 148"
          fill="none"
          strokeWidth={1.4}
          markerEnd="url(#arrNeon)"
          className="flow stroke-neon"
        />
        <Node x={162} y={150} w={112} label="book_detail" tone="neon" breathe />
        <text x={274} y={144} textAnchor="end" fontSize={8.5} className="fill-neon">
          healed · v4
        </text>

        {/* ── en.wikipedia.org ── */}
        <rect x={312} y={52} width={272} height={244} rx={8} fill="none" strokeDasharray="4 6" className="stroke-line" />
        <text x={324} y={44} fontSize={10} className="fill-dim">
          en.wikipedia.org
        </text>
        <text x={584} y={44} textAnchor="end" fontSize={10} className="fill-dim">
          v3
        </text>

        <Node x={336} y={96} w={96} label="main_page" tone="neon" />
        <Node x={452} y={96} w={118} label="search_results" tone="neon" />
        <Node x={452} y={166} w={118} label="article" tone="neon" />
        <Node x={330} y={166} w={96} label="category" tone="neon" />

        <Edge d="M 432 111 L 450 111" marker="arr" />
        <Edge d="M 511 126 L 511 164" marker="arr" />
        <Edge d="M 384 126 L 384 164" marker="arr" />
        <Edge d="M 426 181 L 450 181" marker="arr" />

        {/* the JSON endpoint found under the search page */}
        <path
          d="M 460 126 L 384 232"
          fill="none"
          strokeWidth={1.1}
          strokeDasharray="3 5"
          className="stroke-pulse/70"
        />
        <g style={{ filter: "drop-shadow(0 0 8px rgba(57,225,255,0.6))" }} className="breathe">
          <polygon points="384,232 418,250 384,268 350,250" className="fill-[#062330] stroke-pulse" strokeWidth={1.2} />
        </g>
        <text x={384} y={287} textAnchor="middle" fontSize={9} className="fill-pulse">
          GET /w/rest.php/v1/search
        </text>
        <text x={384} y={299} textAnchor="middle" fontSize={8.5} className="fill-dim">
          endpoint under the page — no click needed
        </text>

        {/* ── a task on a mapped site ── */}
        <text x={16} y={340} fontSize={10} className="fill-dim">
          a task on a mapped site
        </text>
        <text x={16} y={372} fontSize={10.5} className="fill-ink">
          task →
        </text>

        <Node x={88} y={352} w={78} label="lookup" tone="neon" />
        <Node x={186} y={352} w={62} label="plan" tone="neon" />
        <Node x={268} y={352} w={74} label="script" tone="neon" />
        <Node x={362} y={352} w={80} label="answer" tone="neon" />

        <Edge d="M 72 367 L 86 367" marker="arrPulse" tone="pulse" />
        <Edge d="M 166 367 L 184 367" marker="arrPulse" tone="pulse" />
        <Edge d="M 248 367 L 266 367" marker="arrPulse" tone="pulse" />
        <Edge d="M 342 367 L 360 367" marker="arrPulse" tone="pulse" />

        <text x={127} y={398} textAnchor="middle" fontSize={8.5} className="fill-dim">
          1–7 ms · no model
        </text>
        <text x={217} y={398} textAnchor="middle" fontSize={8.5} className="fill-dim">
          1 call, or 0
        </text>
        <text x={305} y={398} textAnchor="middle" fontSize={8.5} className="fill-dim">
          verified
        </text>
        <text x={402} y={398} textAnchor="middle" fontSize={8.5} className="fill-dim">
          0 false accepts
        </text>

        {/* ── legend ── */}
        <g fontSize={9} className="fill-dim">
          <rect x={16} y={424} width={10} height={10} rx={2.5} className="fill-[#07231a] stroke-neon" />
          <text x={32} y={433}>verified template</text>
          <polygon points="176,424 184,429 176,434 168,429" className="fill-[#062330] stroke-pulse" />
          <text x={190} y={433}>JSON endpoint</text>
          <rect x={280} y={424} width={10} height={10} rx={2.5} className="fill-[#240a12] stroke-flare" />
          <text x={296} y={433}>broken template</text>
          <line x1={412} y1={429} x2={440} y2={429} strokeDasharray="3 4" className="stroke-neon" strokeWidth={1.4} />
          <text x={446} y={433}>heal edge</text>
        </g>
      </g>
    </svg>
  );
}
