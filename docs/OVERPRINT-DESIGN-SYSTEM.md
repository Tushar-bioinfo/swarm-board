# Overprint Astrolabe — Editorial Report & Dashboard Design System Handoff

A reusable visual specification distilled from Swarm Board's production UI. Hand this document directly to any designer or AI coding agent to build **high-craft scientific reports, technical monographs, interactive papers, and live telemetry tools** with the exact same aesthetic, restraint, and legibility.

---

## 1. Core Aesthetic Philosophy ("Two-Ink Risograph Meets Precision Instrument")

1. **Print discipline over SaaS chrome.** Treat every screen like a printed monograph plate, not a nested stack of grey cards. Avoid heavy boxes, drop-shadow panels, gradients, neon glows, or status traffic lights (no green/yellow/orange/red rainbow).
2. **Three inks on one paper ground.** Every surface uses one paper ground (`--paper`), one readable body ink (`--ink`), one muted metadata ink (`--soft`), and strictly **three chromatic printing plates**:
   - **Primary ink (`--a2`)**: Live work, structure, primary data series, active edges.
   - **Secondary ink (`--a3`)**: Completed work, hierarchy trunks, secondary bars, column hover wash.
   - **Attention / Registration plate (`--a1`, hot pink `#FF4F8B`)**: Reserved **exclusively** for things that need a human (`waiting`, `failed`, active focus plate, hovered table cell, gauge needles, and duotone offset shadow). Never use pink for decorative chrome.
3. **Duotone registration (offset second plate).** Instead of boxing a selected item in a glowing rectangle, **offset a second chromatic plate** by `2px–5px` (`box-shadow: 2px 2px 0 var(--a1)`, `text-shadow: .045em .04em 0 var(--a1)`, or `mix-blend-mode: screen` on dark / `multiply` on paper). Unrelated context dims quietly (`opacity: 0.25–0.30`); attention marks stay bright.
4. **Zero halftone dots, zero cloudy blur blobs.** Keep silhouettes flat, crisp, and geometric or finely ringed — let subtle paper grain (`opacity: 0.9–1.0`, `220px` tile, `screen` / `multiply`) carry texture without muddying typography or data.
5. **Less text, more signal ("Editorial Restraint").**
   - Never add explanatory paragraphs, "how to read this" walls, or hero marketing copy onto data canvases.
   - Put the headline conclusion in **one crisp lead sentence** with inline underlined entity links (`.link-word` in `--a2`, `.link-word.pk` in `--a1`).
   - Hide secondary details inside **frosted-glass hover flashcards** (progressive disclosure) and collapsible `<details class="fold">` drawers.
   - Every number uses `font-variant-numeric: tabular-nums lining-nums`. Missing or unknown values never show `0` or `N/A` — they print in quiet **corner-bracketed cells** (`⌜Unknown⌟`) or `—`. Estimated prices carry `~`; lower-bound floors carry `≥`.

---

## 2. Theme Token System (Night Default · Day Paper · Nocturne Cobalt)

Copy these exact `:root` and `html[data-theme=...]` tokens into any report or web app. Every component references tokens only — zero hardcoded hex colors in component rules.

```css
:root {
  /* Typography stack (offline-safe; inline Big Shoulders Display 900 + Space Grotesk 600 WOFF2 for flashcards) */
  --disp:  "Big Shoulders Display", "Arial Narrow", sans-serif;
  --grot:  "Space Grotesk", "Noto Sans", system-ui, sans-serif;
  --serif: "Noto Serif Display", "Iowan Old Style", Georgia, "Liberation Serif", serif;
  --sans:  "Noto Sans", "Segoe UI", "Helvetica Neue", Arial, sans-serif;
  --mono:  "JetBrains Mono", "SF Mono", Menlo, Consolas, "Liberation Mono", monospace;
  --hdr:   52px;
}

/* 1. NIGHT (Default) — Obsidian ground, electric cyan + soft violet + hot pink */
html[data-theme="night"] {
  --paper: #08080B;   --paper-2: #12131B;   --paper-3: #1B1C28;
  --ink:   #F2E8D5;   --soft:    #A6A199;
  --a2:    #5CCBF2;   --a3:      #A99BFF;   --a1:      #FF4F8B;
  --a1-ink:#08080B;   --on-plate:#14060E;   --plum:    #B5487F;
  --rule:  rgba(242, 232, 213, .30);
  --hair:  rgba(242, 232, 213, .11);
  --blend: screen;
  --glass: rgba(18, 20, 34, .52);
  --glass-edge: rgba(92, 203, 242, .34);
  --sheen: rgba(170, 230, 255, .10);
  --row-wash: rgba(255, 79, 139, .13);
  --col-wash: rgba(169, 155, 255, .17);
  --x-wash:   rgba(255, 79, 139, .26);
  --row-key:  rgba(92, 203, 242, .14);
  --chip:       rgba(242, 232, 213, .08);
  --chip-run:   rgba(92, 203, 242, .22);
  --chip-alarm: rgba(255, 79, 139, .34);
  --card-shadow: 0 24px 46px -18px rgba(0, 0, 0, .92), 0 2px 8px rgba(0, 0, 0, .40);
  color-scheme: dark;
}

/* 2. DAY (Warm Riso Paper Twin) — Cream stock, royal cobalt + cerulean + hot pink */
html[data-theme="day"] {
  --paper: #EFE4CC;   --paper-2: #F6EEDC;   --paper-3: #E0D2B4;
  --ink:   #1B1730;   --soft:    #5E5663;
  --a2:    #3D2DA8;   --a3:      #2A93C9;   --a1:      #FF4F8B;
  --a1-ink:#1B1730;   --on-plate:#1B1730;   --plum:    #8E3F86;
  --rule:  rgba(27, 23, 48, .34);
  --hair:  rgba(27, 23, 48, .12);
  --blend: multiply;
  --glass: rgba(248, 241, 226, .56);
  --glass-edge: rgba(61, 45, 168, .30);
  --sheen: rgba(255, 253, 246, .72);
  --row-wash: rgba(255, 79, 139, .15);
  --col-wash: rgba(61, 45, 168, .08);
  --x-wash:   rgba(255, 79, 139, .28);
  --row-key:  rgba(61, 45, 168, .10);
  --chip:       rgba(27, 23, 48, .06);
  --chip-run:   rgba(61, 45, 168, .16);
  --chip-alarm: rgba(255, 79, 139, .34);
  --card-shadow: 0 18px 36px -16px rgba(28, 23, 51, .42), 0 2px 6px rgba(28, 23, 51, .10);
  color-scheme: light;
}

/* 3. NOCTURNE (Optional Cobalt Blueprint) — Deep midnight blue, cyan + periwinkle + hot pink */
html[data-theme="nocturne"] {
  --paper: #0E1446;   --paper-2: #161D58;   --paper-3: #1F2767;
  --ink:   #F4EAD8;   --soft:    #A3ACD8;
  --a2:    #5CCBF2;   --a3:      #B4A6FF;   --a1:      #FF4F8B;
  --a1-ink:#0E1446;   --on-plate:#160E3C;   --plum:    #C2508F;
  --rule:  rgba(244, 234, 216, .30);
  --hair:  rgba(244, 234, 216, .12);
  --blend: screen;
  --glass: rgba(26, 33, 98, .44);
  --glass-edge: rgba(92, 203, 242, .40);
  --sheen: rgba(170, 230, 255, .16);
  --row-wash: rgba(255, 79, 139, .17);
  --col-wash: rgba(92, 203, 242, .13);
  --x-wash:   rgba(255, 79, 139, .30);
  --row-key:  rgba(92, 203, 242, .16);
  --chip:       rgba(244, 234, 216, .09);
  --chip-run:   rgba(92, 203, 242, .24);
  --chip-alarm: rgba(255, 79, 139, .36);
  --card-shadow: 0 24px 46px -18px rgba(2, 3, 26, .92), 0 2px 8px rgba(2, 3, 26, .35);
  color-scheme: dark;
}

::selection { background: var(--a1); color: var(--on-plate); }
```

**Contrast rule:** Always use dark ink (`--a1-ink` / `--on-plate`, `>= 6.4:1`) on `#FF4F8B` badges and hovered table cells — never white text on hot pink (`3.11:1` fails WCAG AA).

---

## 3. Typography & Scale

| Role | Font Family | Weight & Size / Line | Tracking | Usage |
|---|---|---|---|---|
| **Hero KPI** | `var(--serif)` | `400 92px / 1.0` | `-0.045em` | Primary figure on report spread (`≥~$31.83`, `94.2%`) |
| **Page Title (`h1`)** | `var(--serif)` | `400 52px / 58px` | `-0.035em` | Report / section title (sentence case, never ALL CAPS) |
| **Section / Drawer (`h2`)** | `var(--serif)` | `400 26–30px / 32–36px` | `-0.02em` | Sub-headings, canvas node names (`21px`), gauge numerals (`26px`) |
| **Flashcard Hero Number** | `var(--disp)` | `900 36px / 0.95` | `+0.01em` | Condensed display price/metric with `.045em .04em 0 var(--a1)` duotone shadow |
| **Flashcard UI / Micro-Caps** | `var(--grot)` | `600 9–15.5px / 1.0–1.15` | `+0.10–0.15em` | Card titles, role tags, `TIME / TOKENS / TOOLS` labels, gauge kickers |
| **Editorial Lead** | `var(--sans)` | `400 17px / 27px` | `0` | Single-sentence summary under `h1` (`max-width: 820px`, `color: var(--soft)`) |
| **Body & Table Cells** | `var(--sans)` | `400 14.5px / 20px` | `0` | Tabular figures enabled globally (`tabular-nums lining-nums`) |
| **Table Column Headers** | `var(--sans)` | `600 11px / 16px` | `+0.09em` | Uppercase, `color: var(--soft)`, sandwiched between `1.5px` top & `1px` bottom `--rule` |
| **Code / Models / IDs** | `var(--mono)` | `400 12.5px / 19px` | `0` | Model slugs, citations (`file.py:42`), keyboard hints |

---

## 4. Layout & Spacing Rhythm

- **Header (`--hdr: 52px`):** Whisper-quiet single bar, `padding: 0 28px`, full-width hairline divider inset `28px` from both edges. Active navigation tab gets a **duotone two-plate underline**: `height: 2px; background: var(--a2); box-shadow: 2px 2px 0 var(--a1)`.
- **Report Page Container (`.page`):** `max-width: 1180px` (standard tables/monographs) or `1320px` (two-column spreads), `padding: 26px 40px 120px` (`20px 18px 100px` below `900px`).
- **Two-Column Editorial Spread (`.spread`):** `display: grid; grid-template-columns: minmax(0, 1fr) minmax(0, 1fr); gap: 0 64px;` — generous `64px` center gutter with **no vertical divider line** (whitespace separates columns).
- **Zero Card Soup:** Never wrap tables, charts, or paragraphs in bordered cards on report pages. Let horizontal `1.5px` book-rules (`--rule`) and `1px` hairlines (`--hair`) structure the page cleanly.

---

## 5. Book-Page Table (`.bk-table`) & Duotone Plate Hover Mechanics

This is the signature report table pattern (Booktabs rules + Fable Video duotone pink/violet plate hover):

- **Rules:** `1.5px solid var(--rule)` above `thead`, `1px solid var(--rule)` below `thead`, `1px solid var(--hair)` between rows, `1.5px solid var(--rule)` after the final row. **Zero vertical column borders.**
- **Caption:** `caption-side: top; text-align: left;` — bold figure number (`Table 1`) followed by quiet sentence-case summary (`color: var(--soft)`).
- **Row height:** `34px` (`30px` in `.compact`), `padding: 6px 10px`, right-aligned `.num` columns.
- **Crosshair Duotone Plate Hover (Row + Column + Active Cell):**
  - Hovering a row washes it in translucent pink (`--row-wash`) with a `3px` left pink edge (`box-shadow: inset 3px 0 0 var(--a1)`).
  - Hovering a column washes every cell in that column in violet/cobalt (`--col-wash`) and bars the column header (`box-shadow: inset 0 -3px 0 var(--a1)`).
  - The **active hovered cell** (`.is-cell`) prints as a **solid hot-pink plate** (`background: var(--a1); color: var(--on-plate); box-shadow: 3px 3px 0 var(--a2)` — crisp offset cyan/cobalt second plate!).
  - **Missing values (`.missing span`):** Rendered with delicate `5px × 5px` top-left and bottom-right corner brackets (`⌜Unknown⌟`) in `--soft`, never blank or `$0.00`.
  - **Alarm words (`.st.alarm`):** Highlighted with a lower-half pink marker swipe (`linear-gradient(to bottom, transparent 58%, var(--chip-alarm) 58%, var(--chip-alarm) 92%, transparent 92%)`) instead of a loud red pill.

```css
.bk-table { border-collapse: collapse; width: 100%; font: 400 14.5px/20px var(--sans); font-variant-numeric: tabular-nums lining-nums; }
.bk-table th { font: 600 11px/16px var(--sans); letter-spacing: .09em; text-transform: uppercase; color: var(--soft); padding: 8px 10px; border-top: 1.5px solid var(--rule); border-bottom: 1px solid var(--rule); }
.bk-table td { height: 34px; padding: 6px 10px; border-bottom: 1px solid var(--hair); }
.bk-table tbody tr:last-child td { border-bottom: 1.5px solid var(--rule); }
.bk-table tbody tr:hover td { background: var(--row-wash); }
.bk-table tbody tr:hover td:first-child { box-shadow: inset 3px 0 0 var(--a1); }
.bk-table td.is-col { background: var(--col-wash); }
.bk-table th.is-col { color: var(--ink); box-shadow: inset 0 -3px 0 var(--a1); }
.bk-table td.is-cell { background: var(--a1) !important; color: var(--on-plate); box-shadow: 3px 3px 0 var(--a2); }
```

---

## 6. Frosted-Glass Two-Edge Hover Flashcard (`#gloss`)

Use this exact card for notation glossaries, chart tooltips, entity definitions, and agent cards:

- **Sharp `0px` corners** (editorial index card, never rounded pill-card).
- **Translucent frosted glass:** `background: linear-gradient(var(--sheen), transparent 44px), var(--glass); backdrop-filter: blur(18px) saturate(145%); border: 1px solid var(--glass-edge);`
- **Two-color registration edges (directional):**
  - `::before` — a `3px` primary-ink rule (`--a2`) along the edge **facing** the hovered target, with a rotated `10px` diamond caret (`.g-caret`) pointing at the target and joined by a `1px` dotted leader line (`stroke-dasharray: 2 3`) ending in a `2.2px` pink dot on the target's rim.
  - `::after` — an L-shaped `3px` hot-pink registration frame (`--a1`) **offset `5px` away** from the target (`transform: translate(5px, 5px); border-width: 0 3px 3px 0;`).
- **Four-band compact anatomy (`width: 288px`):**
  1. **Header:** `22px` glyph + `Space Grotesk 600 15.5px` title + uppercase `9px` role/category tag in `1px solid var(--glass-edge)`.
  2. **Hero Metric Row:** `Big Shoulders Display 900 36px` figure with pink offset registration shadow + right-aligned segmented bar chip (e.g., effort level) with `2px 2px 0 var(--a1)`.
  3. **3-Column Micro-Grid:** Hairline-divided `3` tabular stats (`8.5px` uppercase `--soft` label above `13.5px` `Space Grotesk` value), bounded top & bottom by `1px solid var(--rule)`.
  4. **Plain Meaning + Quiet Footer:** Max 2-line plain-English description (`12.8px`, `-webkit-line-clamp: 2`) + hairline-separated `9px` uppercase metadata/hint footer (`MODEL · STATE` on left, `CLICK · PIN` on right).

---

## 7. Data Graphics, Gauges & Astrolabe Grammar

- **Stacked Proportion Bars (`.costbar` / `.tokbar`):** Flat `2px`-gapped flex segments (`height: 24–26px`) using `--a2` (own / uncached input), `--a3` (direct children), `--a2` at `38%` (deeper / cached), and a `1.5px` vertical stripe hatch (`repeating-linear-gradient(90deg, var(--a2) 0 1.5px, transparent 1.5px 4px)`) for output or special slices. Hovering a slice outlines it in `1.5px solid var(--a1)`.
- **Time-Series & Concurrency Charts (`.rhythm` / `.spline`):** Crisp `1.6–1.8px` `--a2` stroke (`vector-effect: non-scaling-stroke`), soft `--a3` area fill at `--wash-a`, zero gridlines, minimal `0m … end` bottom axis only. Mark inferred/spread values explicitly with diagonal hatch + 1-line caption honesty note.
- **Inline Bottom-Center Speedometer Gauges (`#gauges`):** Compact open-arc gauges (`4px` `--hair` track, `4px` `--a2`/`--a3` fill, `1px` `--rule` ticks, `1.8px` `--a1` needle + hub) paired with a single inline serif readout (`22 / 29 active`, `6.4k tok/min`) — centered directly inside the bottom footer bar between the left legend and right stats/controls, with secondary metrics (`$/h`, peak concurrency) disclosed in the gauge's frosted-glass hover flashcard.
- **Unified Astrolabe Contour Nodes & Recursive Drill-Down:** Every graph node (root, orchestrator, worker, and folded multi-worker cluster) shares one precision celestial-contour language: luminous core, concentric rings, fine radial calibration ticks, fast orbiting cyan marker bead (`~2s` revolution) on live/running items (paused under `prefers-reduced-motion` or `Still`), and calibrated radial sector dials for large worker groups. Double-clicking any cluster or orchestrator re-roots the map around it inside a full astrolabe reticle with a top-left editorial breadcrumb (`root › Branch › Sub-branch · N workers · cost [← Back] [Root]`) and branch-scoped gauges.

---

## 8. Checklist When Reusing This Style for Future Reports

1. Start from **Night** (`#08080B`) for interactive tools/monitors or **Day** (`#EFE4CC`) for print-style longform reports, and always wire the twin theme toggle (`T`) so readers can switch cleanly.
2. Cap prose to **one lead sentence per section** and **two lines inside hover flashcards** — move definitions, methodology, and raw numbers into hoverables, tables, and collapsible `<details>` folds.
3. Never use more than the **three chromatic inks (`--a2`, `--a3`, `--a1`)**; reserve `--a1` (`#FF4F8B`) strictly for anomalies, needles, selection, and active hover plates.
4. Keep every report **100% self-contained and offline-capable** (zero external CDNs, clean fallback fonts if WOFF2 isn't inlined, automatic demo fallback when opened without a backend).
