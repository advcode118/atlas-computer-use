---
# gstack: design-md-format=spec
name: Atlas Stats
description: A surveyor's chart table at night — green-black ink, bone hairlines, one hi-vis orange that only ever means "Atlas reused a saved route".
colors:
  bg: "#0B0F0E"
  surface: "#121816"
  raised: "#18201D"
  line: "#26302C"
  line-strong: "#323D38"
  text: "#E8E6DF"
  text-muted: "#8C948F"
  text-faint: "#5F6863"
  primary: "#F2601F"
  on-primary: "#140803"
  primary-hover: "#FF7436"
  series-first-visit: "#2AA3AF"
  success: "#3FAE66"
  warning: "#C47F16"
  neutral-external: "#5A625E"
  error: "#FF4D4D"
typography:
  display:
    fontFamily: Archivo
    fontWeight: 800
    fontStretch: 125%
    fontSize: clamp(28px, 4.2vw, 52px)
    letterSpacing: -0.01em
  numeral:
    fontFamily: Archivo
    fontWeight: 700
    fontStretch: 62%
    fontSize: clamp(48px, 7vw, 96px)
  heading:
    fontFamily: Archivo
    fontWeight: 800
    fontStretch: 112%
    fontSize: 18px
  body:
    fontFamily: Archivo
    fontWeight: 400
    fontStretch: 100%
    fontSize: 15px
    lineHeight: 1.5
  label:
    fontFamily: Martian Mono
    fontStretch: 87.5%
    fontSize: 11px
    letterSpacing: 0.02em
  mono:
    fontFamily: Martian Mono
    fontStretch: 87.5%
    fontFeature: tnum
rounded:
  sm: 4px
  md: 6px
  full: 9999px
spacing:
  xs: 4px
  sm: 8px
  md: 16px
  lg: 24px
  xl: 32px
  2xl: 48px
components:
  button-primary:
    backgroundColor: "{colors.primary}"
    textColor: "{colors.on-primary}"
    rounded: "{rounded.sm}"
  button-primary-hover:
    backgroundColor: "{colors.primary-hover}"
  input:
    borderColor: "{colors.line-strong}"
    rounded: "{rounded.sm}"
  panel:
    backgroundColor: "{colors.surface}"
    borderColor: "{colors.line}"
    rounded: "{rounded.md}"
  nav-link:
    textColor: "{colors.text-muted}"
---

# Atlas Stats

## Overview

**Creative North Star:** a surveyor's chart table at night. Atlas maps sites, so the page reads like survey instruments: ink ground, bone hairlines, one hi-vis marker colour.
**Product context:** the statistics site for Atlas, a site-map runtime for computer-use agents, showing the Atlas approach only (gpt-6.1-sol, plus the claude-opus new-site run, labelled as such). Readers are reviewers and demo viewers judging the work.
**Memorable thing:** asking again is almost free. Every layout decision serves the first-visit → repeat collapse (14.9 s → 1.4 s, $0.0179 → $0.0012).
**Mode per surface:** Scoreboard = Persuade through data; Evidence = Operate (sortable tables); New sites = Read.
**Reference sites:** Grafana and PostHog (dense dark data), Plausible (few numbers, one chart), agent leaderboards (tooltips and drill-down to run files).
**Key characteristics:**
- The hero is a real chart (a beeswarm of every task), not a slogan.
- Huge ultra-condensed numerals next to expanded headings.
- Orange appears only where Atlas reused a saved script.
- Every number names its run file.

## Colors

**Strategy:** Committed dark. Neutrals carry a slight green cast from the ink; one accent.
**Light or dark:** dark only, by the user's explicit choice; the page is a showcase viewed on screens and projectors.
- `primary` (survey orange) = reuse or the fast path, and the primary button. Never warnings.
- `series-first-visit` (sea-glass) = a newly written script and first visits. The orange and sea-glass pair passes the dataviz validator on `surface` (CVD ΔE 18.6).
- Status colours (`success`, `warning`, `neutral-external`, `error`) mean pass / abstain / external / false accept. The pass/abstain pair is in the CVD floor band (ΔE 7.1), so statuses always ship with an icon and a word.
- Depth comes from three surface steps (bg → surface → raised) and 1px lines, not shadows.

## Typography

Archivo variable (Google Fonts, wght 100–900, wdth 62–125) and Martian Mono (Google Fonts, OFL, wght 100–800, wdth 75–112.5). Load:
`https://fonts.googleapis.com/css2?family=Archivo:wdth,wght@62..125,100..900&family=Martian+Mono:wdth,wght@75..112.5,100..800&display=swap`
- Width carries the hierarchy: 125 for display, 112 for panel headings, 100 for body, 62 for stat numerals.
- Martian Mono at 87.5% width for axis ticks, labels, table figures and source tags, always with tabular figures.
- Never put numerals in body width; never set body text in mono.

## Layout

12-column grid, max width 1280px, 32px gutters (16px under 640px). The order is: hero chart full width → six-tile KPI strip → unequal 7/5 chart pairs → full-width new-sites panel → evidence tables. The grid collapses to one column under 960px. The KPI strip goes 6 → 3 → 2 columns.

## Elevation & Depth

Flat. Panels are `surface` with a 1px `line` border. The only shadow is on the tooltip: 0 6px 18px rgba(0,0,0,.45), with a real offset. No glows.

## Shapes

4px for controls and bar ends, 6px for panels. Status cells are 3px. Dots are circles. Nothing is pill-shaped except legend swatches.

## Components

- **Panel:** surface background, 24px padding, an h2 (Archivo 800 at 112%) plus one muted sentence of method.
- **KPI tile:** a numeral (62% width, 44px), a 2-line plain-English label, and a mono source tag.
- **Charts:** inline SVG sized from clientWidth. Every mark has a hover tooltip with a hit target larger than the mark. One axis only. Legends are shown for 2 or more series.
- **Button:** primary orange, secondary raised with a strong line, ghost muted. Every button has hover, focus-visible (2px bone outline) and disabled (40% opacity) states.
- **Table:** mono figures, right-aligned, sortable headers with an orange sort arrow, an empty state row.
- **Status:** icon + word + colour, never colour alone.

## Do's and Don'ts

- Do give every figure a source (run file or log line).
- Do label the model on every panel that isn't gpt-6.1-sol.
- Do show external rows, in grey, rather than hiding them.
- Do use orange only for reuse or the fast path.
- Don't use neon glows, gradients, glass panels or purple.
- Don't use dual-axis charts; put $ and seconds in separate views.
- Don't put a kicker above a heading or an icon tile above a section.
- Don't claim zero false accepts without saying which run.

## Motion

- **Approach:** intentional.
- **Easing:** enter ease-out; move cubic-bezier(.2,.7,.2,1).
- **Duration:** hovers 150ms; tooltip 100ms.
- **The one authored moment:** on load, hero dots fly in from 40 s to their real time over 900 ms, staggered by row. It is skipped under prefers-reduced-motion.

## Decisions Log
| Date | Decision | Rationale |
|------|----------|-----------|
| 2026-11-22 | Initial design system created | /design-consultation: stats-first Atlas Sol site, memorable = repeat is almost free; web research (Grafana, PostHog, Plausible, agent leaderboards); HTML preview with real run data |
