"""Self-contained CSS, inline SVG card back and the interactive HTML/JS renderer
for the manual duel table at /playtest.

Layout and interaction follow common browser dueling-simulator conventions
(card preview on the side, click-a-card action menus, zone choice, pile viewers,
an action log); everything is original code and works offline with no build step.
"""

from __future__ import annotations

PLAYTEST_BOARD_CSS = """
<style id="oy-visual-playtest-css">
/* ==========================================================================
   OpenYuGi Playtest Board — manual duel table (Master Rule 5 mat)
   Layout: [card preview] [mat with both hands] [duel controls + action log]
   Card width --cw is computed by the renderer so the whole table fits the viewport.
   ========================================================================== */
#oy-playtest-board-mount {
  --cw: 72px;
  --ch: calc(var(--cw) * 1.4576);
  --gap: 6px;
  --board-h: 760px;
  /* Set by fitBoard(): bottom-hand card size relative to --cw, and the zoom of the
     preview/controls panels (1 except on large screens, where their columns grow). */
  --hand-scale: 0.82;
  --pz: 1;
}
.oy-vp-shell {
  display: grid;
  grid-template-columns: clamp(210px, 17vw, 290px) minmax(0, 1fr) clamp(230px, 17vw, 300px);
  grid-template-areas: "preview table side";
  gap: 10px;
  width: 100%;
  min-width: 0;
  align-items: start;
  font-family: var(--oy-font-body);
  color: #e2e8f0;
}
/* Large screens: wider preview and controls columns (their content is zoomed to fit,
   see --pz). Keep the breakpoint in sync with LARGE_W/LARGE_H in fitBoard(). */
@media (min-width: 1600px) and (min-height: 760px) {
  .oy-vp-shell {
    grid-template-columns: clamp(290px, 22vw, 600px) minmax(0, 1fr) clamp(300px, 22vw, 600px);
  }
  /* The zoomed preview must stay inside the viewport on shorter screens (e.g. 1920x880):
     cap the artwork at half the viewport height and scroll the rest of the panel. */
  .oy-vp-shell .oy-vp-preview { max-height: calc((100vh - 16px) / var(--pz)); overflow-y: auto; }
  .oy-vp-shell .oy-vp-pv-art { max-width: calc(50vh / var(--pz) * 59 / 86); }
}
@media (max-width: 1500px) {
  .oy-vp-shell {
    grid-template-columns: minmax(0, 1fr) clamp(230px, 24vw, 290px);
    grid-template-areas: "table preview" "table side";
    grid-template-rows: auto 1fr;
  }
  /* Preview and controls share the right column: no sticky preview here, or it would
     slide over the LP panels while the column scrolls. */
  .oy-vp-shell .oy-vp-preview { position: static; }
  .oy-vp-shell .oy-vp-side { max-height: none; }
  .oy-vp-preview .oy-vp-pv-card { grid-template-columns: 96px minmax(0, 1fr); }
  .oy-vp-preview .oy-vp-pv-art { width: 96px; }
  .oy-vp-preview .oy-vp-pv-desc { max-height: 150px; }
}
@media (max-width: 820px) {
  .oy-vp-shell {
    grid-template-columns: minmax(0, 1fr);
    grid-template-areas: "table" "preview" "side";
  }
}
.oy-vp-panel {
  background: rgba(10, 13, 26, 0.82);
  border: 1px solid rgba(255, 255, 255, 0.09);
  border-radius: 12px;
  padding: 8px;
  min-width: 0;
}
.oy-vp-panel-title {
  font-size: 10px;
  font-weight: 800;
  letter-spacing: 0.08em;
  text-transform: uppercase;
  color: #94a3b8;
  margin: 0 0 5px;
  display: flex;
  justify-content: space-between;
  align-items: center;
  gap: 6px;
}

/* ---------- Card preview (left) ---------- */
.oy-vp-preview { grid-area: preview; position: sticky; top: 8px; zoom: var(--pz); }
.oy-vp-pv-card { display: grid; grid-template-columns: minmax(0, 1fr); gap: 8px; }
.oy-vp-pv-art {
  width: 100%;
  aspect-ratio: 59 / 86;
  border-radius: 8px;
  overflow: hidden;
  background: #0b0d18;
  box-shadow: 0 8px 22px rgba(0, 0, 0, 0.6);
  margin: 0 auto;
}
.oy-vp-pv-art .oy-vp-card-art { object-fit: contain; }
.oy-vp-pv-name { font-size: 14px; font-weight: 800; color: #f8fafc; line-height: 1.25; }
.oy-vp-pv-type { font-size: 11.5px; font-weight: 700; color: #c4b5fd; margin-top: 2px; }
.oy-vp-pv-stats { display: flex; flex-wrap: wrap; gap: 4px; margin-top: 5px; }
.oy-vp-pv-chip {
  font-size: 10.5px;
  font-weight: 800;
  padding: 1px 6px;
  border-radius: 999px;
  background: rgba(255, 255, 255, 0.07);
  border: 1px solid rgba(255, 255, 255, 0.14);
  color: #e2e8f0;
  font-family: var(--oy-font-mono);
}
.oy-vp-pv-chip.atk { color: #fca5a5; border-color: rgba(248, 113, 113, 0.45); }
.oy-vp-pv-chip.def { color: #93c5fd; border-color: rgba(96, 165, 250, 0.45); }
.oy-vp-pv-chip.lvl { color: #fde68a; border-color: rgba(250, 204, 21, 0.45); }
.oy-vp-pv-status { font-size: 10.5px; color: #94a3b8; margin-top: 4px; }
.oy-vp-pv-desc {
  font-size: 11.5px;
  line-height: 1.45;
  color: #cbd5e1;
  white-space: pre-wrap;
  overflow-y: auto;
  max-height: 260px;
  margin-top: 6px;
  padding-right: 3px;
}
.oy-vp-pv-mats { margin-top: 6px; display: flex; flex-direction: column; gap: 3px; }
.oy-vp-pv-mat {
  display: flex; align-items: center; justify-content: space-between; gap: 4px;
  font-size: 11px; padding: 3px 5px; border-radius: 6px; background: rgba(255, 255, 255, 0.05);
}
.oy-vp-pv-mat span { overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }

/* ---------- Table (center) ---------- */
.oy-vp-table {
  grid-area: table;
  position: relative;
  min-width: 0;
  display: flex;
  flex-direction: column;
  gap: 6px;
  align-items: center;
  user-select: none;
}
.oy-vp-mat {
  position: relative;
  display: grid;
  grid-template-columns: repeat(7, var(--cw));
  grid-template-rows: repeat(5, var(--ch));
  gap: var(--gap);
  padding: 8px;
  border-radius: 14px;
  background:
    radial-gradient(ellipse 80% 40% at 50% 0%, rgba(244, 63, 94, 0.10), transparent 70%),
    radial-gradient(ellipse 80% 40% at 50% 100%, rgba(56, 189, 248, 0.11), transparent 70%),
    linear-gradient(180deg, #121629 0%, #0c0f1e 50%, #101629 100%);
  border: 1px solid rgba(255, 255, 255, 0.12);
  box-shadow: inset 0 0 50px rgba(0, 0, 0, 0.5), 0 14px 34px rgba(0, 0, 0, 0.4);
}
.oy-vp-mat::after {
  content: "";
  position: absolute;
  left: 8px; right: 8px;
  top: 50%;
  border-top: 1px dashed rgba(255, 255, 255, 0.07);
  pointer-events: none;
}

/* Zones */
.oy-vp-slot {
  position: relative;
  width: var(--cw);
  height: var(--ch);
  border-radius: 6px;
  border: 1px solid rgba(255, 255, 255, 0.10);
  background: rgba(255, 255, 255, 0.025);
  display: flex;
  align-items: center;
  justify-content: center;
}
.oy-vp-slot.top-side { border-color: rgba(253, 164, 175, 0.20); }
.oy-vp-slot.bottom-side { border-color: rgba(125, 211, 252, 0.22); }
.oy-vp-slot.field-zone { background: rgba(20, 184, 166, 0.06); }
.oy-vp-slot.emz-zone { border-color: rgba(192, 132, 252, 0.45); background: rgba(139, 92, 246, 0.08); }
.oy-vp-slot.st-zone { background: rgba(16, 185, 129, 0.035); }
.oy-vp-slot-code {
  font-family: var(--oy-font-mono);
  font-size: clamp(8px, calc(var(--cw) * 0.15), 12px);
  font-weight: 800;
  letter-spacing: 0.04em;
  color: rgba(226, 232, 240, 0.28);
  pointer-events: none;
  text-align: center;
  line-height: 1.15;
}
.oy-vp-slot.drag-over, .oy-vp-pile.drag-over, .oy-vp-hand.drag-over {
  outline: 2px solid #a78bfa;
  outline-offset: 1px;
}
.oy-vp-slot.oy-vp-target {
  cursor: pointer;
  border: 2px dashed #facc15;
  background: rgba(250, 204, 21, 0.12);
  animation: oyVpPulse 1.1s ease-in-out infinite;
}
@keyframes oyVpPulse {
  0%, 100% { box-shadow: 0 0 0 0 rgba(250, 204, 21, 0.0); }
  50% { box-shadow: 0 0 0 3px rgba(250, 204, 21, 0.35); }
}

/* Piles (Deck / Extra / GY / Banished) */
.oy-vp-pile {
  position: relative;
  width: var(--cw);
  height: var(--ch);
  border-radius: 6px;
  border: 1px solid rgba(255, 255, 255, 0.12);
  background: rgba(255, 255, 255, 0.03);
  padding: 0;
  cursor: pointer;
  color: inherit;
}
.oy-vp-pile:hover { border-color: #c4b5fd; }
.oy-vp-pile .oy-vp-pile-face {
  position: absolute; inset: 0; border-radius: 5px; overflow: hidden;
  box-shadow: var(--pile-depth, none);
}
.oy-vp-pile-label {
  position: absolute;
  top: 2px; left: 2px;
  font-size: clamp(7px, calc(var(--cw) * 0.12), 10px);
  font-weight: 800;
  padding: 0 4px;
  border-radius: 4px;
  background: rgba(2, 6, 23, 0.82);
  color: #e2e8f0;
  z-index: 2;
  pointer-events: none;
}
.oy-vp-pile-count {
  position: absolute;
  right: -4px; bottom: -4px;
  min-width: 22px;
  padding: 1px 5px;
  border-radius: 999px;
  background: #f8fafc;
  color: #0f172a;
  font-family: var(--oy-font-mono);
  font-size: 11px;
  font-weight: 900;
  text-align: center;
  z-index: 3;
  box-shadow: 0 2px 6px rgba(0, 0, 0, 0.6);
  pointer-events: none;
}
.oy-vp-pile.empty .oy-vp-pile-count { background: #334155; color: #cbd5e1; }
.oy-vp-pile.deck-out { border-color: #f43f5e; }

/* Middle row: phase indicator & LP chips */
.oy-vp-mid {
  width: var(--cw);
  height: var(--ch);
  display: flex;
  flex-direction: column;
  align-items: center;
  justify-content: center;
  gap: 3px;
  text-align: center;
}
.oy-vp-phase-big {
  font-family: var(--oy-font-mono);
  font-size: clamp(14px, calc(var(--cw) * 0.32), 26px);
  font-weight: 900;
  color: #f5d0fe;
  line-height: 1;
}
.oy-vp-turn-small { font-size: clamp(8px, calc(var(--cw) * 0.13), 11px); font-weight: 800; color: #cbd5e1; }
.oy-vp-lp-chip {
  font-family: var(--oy-font-mono);
  font-weight: 900;
  font-size: clamp(11px, calc(var(--cw) * 0.22), 18px);
  padding: 2px 6px;
  border-radius: 8px;
  border: 1px solid rgba(255, 255, 255, 0.16);
  background: rgba(2, 6, 23, 0.7);
}
.oy-vp-lp-chip.top { color: #fda4af; align-self: center; }
.oy-vp-lp-chip.bottom { color: #7dd3fc; }
.oy-vp-lp-chip-name { font-size: clamp(7px, calc(var(--cw) * 0.11), 10px); color: #94a3b8; font-weight: 700; max-width: 100%; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
.oy-vp-mid.active .oy-vp-lp-chip { box-shadow: 0 0 0 2px rgba(250, 204, 21, 0.55); }

/* Hands */
.oy-vp-hand {
  width: calc(7 * var(--cw) + 6 * var(--gap) + 16px);
  max-width: 100%;
  display: flex;
  justify-content: center;
  align-items: center;
  gap: 0;
  padding: 4px 8px;
  border-radius: 10px;
  background: rgba(8, 11, 22, 0.6);
  border: 1px solid rgba(255, 255, 255, 0.07);
  position: relative;
}
.oy-vp-hand.top { min-height: calc(var(--ch) * 0.62 + 10px); }
.oy-vp-hand.bottom { min-height: calc(var(--ch) * var(--hand-scale) + 10px); }
.oy-vp-hand-label {
  position: absolute;
  left: 8px; top: 3px;
  font-size: 10px;
  font-weight: 800;
  color: #94a3b8;
  pointer-events: none;
}
.oy-vp-hand-empty { font-size: 11px; color: #64748b; }
.oy-vp-hand-slot {
  position: relative;
  transform: rotate(var(--fan-rot, 0deg));
  margin-left: var(--fan-overlap, 0px);
  transition: transform 0.15s, margin 0.15s;
}
.oy-vp-hand-slot:first-child { margin-left: 0; }
.oy-vp-hand.top .oy-vp-hand-slot .oy-vp-card { width: calc(var(--cw) * 0.62); height: calc(var(--ch) * 0.62); }
.oy-vp-hand.bottom .oy-vp-hand-slot .oy-vp-card { width: calc(var(--cw) * var(--hand-scale)); height: calc(var(--ch) * var(--hand-scale)); }
.oy-vp-hand.bottom .oy-vp-hand-slot:hover { transform: translateY(-8px); z-index: 50; }

/* ---------- Cards ---------- */
.oy-vp-card {
  position: relative;
  width: var(--cw);
  height: var(--ch);
  border-radius: 5px;
  border: 1px solid rgba(255, 255, 255, 0.28);
  background: #1a1729;
  overflow: hidden;
  cursor: pointer;
  padding: 0;
  display: block;
  box-shadow: 0 3px 8px rgba(0, 0, 0, 0.55);
  transition: transform 0.18s, box-shadow 0.15s, border-color 0.15s;
}
.oy-vp-card:hover { border-color: #e9d5ff; box-shadow: 0 0 0 1.5px rgba(203, 166, 247, 0.7), 0 6px 14px rgba(0, 0, 0, 0.6); }
.oy-vp-card.selected { border-color: #fbbf24; box-shadow: 0 0 0 2px #fbbf24, 0 0 16px rgba(251, 191, 36, 0.45); }
.oy-vp-card.is-def { transform: rotate(-90deg) scale(0.686); }
.oy-vp-card.oy-vp-target-card { box-shadow: 0 0 0 3px #f43f5e, 0 0 18px rgba(244, 63, 94, 0.6); animation: oyVpPulse 1.1s ease-in-out infinite; }
.oy-vp-card.has-xyz { overflow: visible; box-shadow: -3px 3px 0 0 #4c1d95, -5px 5px 0 0 rgba(192, 132, 252, 0.6), 0 4px 10px rgba(0, 0, 0, 0.6); }
.oy-vp-card-inner { position: relative; width: 100%; height: 100%; border-radius: 4px; overflow: hidden; }
.oy-vp-card-art { width: 100%; height: 100%; object-fit: cover; display: block; pointer-events: none; }
.oy-vp-badge-stack { position: absolute; top: 2px; right: 2px; display: flex; flex-direction: column; gap: 2px; z-index: 4; pointer-events: none; }
.oy-vp-badge { font-family: var(--oy-font-mono); font-size: 8.5px; font-weight: 900; padding: 0 3px; border-radius: 4px; line-height: 1.2; box-shadow: 0 2px 4px rgba(0, 0, 0, 0.7); }
.oy-vp-badge.xyz { background: #312e81; color: #fde047; border: 1px solid #facc15; }
.oy-vp-badge.ctr { background: #78350f; color: #fef08a; border: 1px solid #fbbf24; }
.oy-vp-badge.tok { background: #1e293b; color: #86efac; border: 1px solid #4ade80; }
.oy-vp-badge.fd { background: rgba(15, 23, 42, 0.9); color: #93c5fd; border: 1px solid rgba(147, 197, 253, 0.6); }
.oy-vp-atk-bar {
  position: absolute; left: 0; right: 0; bottom: 0;
  padding: 1px 2px;
  background: rgba(5, 8, 18, 0.86);
  font-family: var(--oy-font-mono);
  font-size: clamp(6px, calc(var(--cw) * 0.115), 11px);
  letter-spacing: -0.03em;
  font-weight: 900;
  color: #f8fafc;
  text-align: center;
  pointer-events: none;
  white-space: nowrap;
  overflow: hidden;
}

/* Procedural card frame (shown until artwork is cached locally) */
.oy-vp-card-frame {
  width: 100%; height: 100%; padding: 3px;
  display: flex; flex-direction: column; justify-content: space-between;
  background: linear-gradient(160deg, var(--f-top, #c97d42), var(--f-bot, #7a421d));
  color: var(--f-ink, #fff7ed);
}
.oy-vp-card-frame.frame-normal  { --f-top: #dfc184; --f-bot: #9d7a3c; --f-ink: #1e1508; }
.oy-vp-card-frame.frame-effect  { --f-top: #d98245; --f-bot: #8a4319; --f-ink: #fff7ed; }
.oy-vp-card-frame.frame-ritual  { --f-top: #6090d8; --f-bot: #294c8a; --f-ink: #eff6ff; }
.oy-vp-card-frame.frame-fusion  { --f-top: #9d5cc4; --f-bot: #532675; --f-ink: #faf5ff; }
.oy-vp-card-frame.frame-synchro { --f-top: #eceef5; --f-bot: #a6aec2; --f-ink: #0f172a; }
.oy-vp-card-frame.frame-xyz     { --f-top: #262938; --f-bot: #0b0d14; --f-ink: #fef3c7; }
.oy-vp-card-frame.frame-link    { --f-top: #2563eb; --f-bot: #102a6b; --f-ink: #eff6ff; }
.oy-vp-card-frame.frame-spell   { --f-top: #1d9b7e; --f-bot: #0f5646; --f-ink: #ecfdf5; }
.oy-vp-card-frame.frame-trap    { --f-top: #bc3a82; --f-bot: #6a1947; --f-ink: #fdf2f8; }
.oy-vp-card-frame.frame-token   { --f-top: #64748b; --f-bot: #334155; --f-ink: #f8fafc; }
.oy-vp-frame-title { font-size: 7px; font-weight: 800; line-height: 1.15; padding: 1px 2px; border-radius: 2px; background: rgba(0, 0, 0, 0.24); white-space: nowrap; overflow: hidden; text-overflow: ellipsis; }
.oy-vp-frame-artbox { flex: 1; margin: 2px 1px; border-radius: 2px; border: 1px solid rgba(255, 255, 255, 0.25); background: linear-gradient(145deg, rgba(15, 23, 42, 0.65), rgba(2, 6, 23, 0.85)); display: flex; align-items: center; justify-content: center; font-size: 13px; }
.oy-vp-frame-stats { font-family: var(--oy-font-mono); font-size: 7px; font-weight: 900; padding: 0 2px; border-radius: 2px; background: rgba(0, 0, 0, 0.34); color: #f8fafc; text-align: center; white-space: nowrap; overflow: hidden; }
.oy-vp-pv-art .oy-vp-frame-title { font-size: 13px; padding: 3px 5px; }
.oy-vp-pv-art .oy-vp-frame-artbox { font-size: 40px; }
.oy-vp-pv-art .oy-vp-frame-stats { font-size: 12px; }

/* ---------- Side panel (right): LP, turn, controls, log ---------- */
.oy-vp-side {
  grid-area: side;
  zoom: var(--pz);
  display: flex;
  flex-direction: column;
  gap: 8px;
  min-width: 0;
  max-height: calc(var(--board-h) / var(--pz));
}
.oy-vp-lp {
  display: grid;
  grid-template-columns: minmax(0, 1fr) auto;
  gap: 4px 6px;
  align-items: center;
}
.oy-vp-lp + .oy-vp-lp { margin-top: 6px; padding-top: 6px; border-top: 1px solid rgba(255, 255, 255, 0.07); }
.oy-vp-lp-who { font-size: 11px; font-weight: 800; color: #cbd5e1; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
.oy-vp-lp-who .tag { font-size: 9px; padding: 0 5px; border-radius: 999px; margin-right: 4px; }
.oy-vp-lp.p1 .tag { background: rgba(56, 189, 248, 0.2); color: #7dd3fc; }
.oy-vp-lp.p2 .tag { background: rgba(244, 63, 94, 0.2); color: #fda4af; }
.oy-vp-lp-val { font-family: var(--oy-font-mono); font-size: 22px; font-weight: 900; color: #f8fafc; text-align: right; position: relative; }
.oy-vp-lp.active .oy-vp-lp-val { color: #fde68a; }
.oy-vp-lp-row { grid-column: 1 / -1; display: flex; gap: 4px; align-items: center; }
.oy-vp-lp-input {
  flex: 1; min-width: 0; height: 26px;
  border-radius: 7px; border: 1px solid rgba(255, 255, 255, 0.16);
  background: rgba(2, 6, 23, 0.7); color: #f8fafc;
  font-family: var(--oy-font-mono); font-size: 12px; padding: 0 7px;
}
.oy-vp-lp-delta {
  position: absolute; right: 0; top: -14px;
  font-size: 11px; font-weight: 900; padding: 0 5px; border-radius: 6px;
  animation: oyVpLpFloat 1.3s ease-out forwards;
}
.oy-vp-lp-delta.neg { background: rgba(244, 63, 94, 0.92); color: #fff; }
.oy-vp-lp-delta.pos { background: rgba(34, 197, 94, 0.92); color: #052e16; }
@keyframes oyVpLpFloat { 0% { opacity: 0; transform: translateY(6px); } 15% { opacity: 1; transform: translateY(0); } 80% { opacity: 1; } 100% { opacity: 0; transform: translateY(-8px); } }
.oy-vp-btn {
  font-size: 11px; font-weight: 800; height: 26px; padding: 0 8px;
  border-radius: 7px; border: 1px solid rgba(255, 255, 255, 0.16);
  background: rgba(255, 255, 255, 0.06); color: #e2e8f0; cursor: pointer; white-space: nowrap;
}
.oy-vp-btn:hover:not(:disabled) { background: rgba(255, 255, 255, 0.14); }
.oy-vp-btn:disabled { opacity: 0.4; cursor: not-allowed; }
.oy-vp-btn.primary { background: rgba(167, 139, 250, 0.25); border-color: rgba(167, 139, 250, 0.7); color: #f5f3ff; }
.oy-vp-btn.neg { color: #fda4af; border-color: rgba(244, 63, 94, 0.4); }
.oy-vp-btn.pos { color: #86efac; border-color: rgba(34, 197, 94, 0.4); }
.oy-vp-btn.danger { color: #fecdd3; border-color: rgba(244, 63, 94, 0.6); background: rgba(244, 63, 94, 0.12); }
.oy-vp-btn-grid { display: grid; grid-template-columns: repeat(3, minmax(0, 1fr)); gap: 4px; }
.oy-vp-btn-grid .oy-vp-btn { padding: 0 4px; }
.oy-vp-phases { display: grid; grid-template-columns: repeat(6, minmax(0, 1fr)); gap: 3px; margin: 4px 0; }
.oy-vp-phase {
  font-family: var(--oy-font-mono); font-size: 10.5px; font-weight: 900; height: 24px;
  border-radius: 6px; border: 1px solid rgba(255, 255, 255, 0.12); background: rgba(255, 255, 255, 0.04);
  color: #94a3b8; cursor: pointer; padding: 0;
}
.oy-vp-phase.active { background: #a78bfa; border-color: #c4b5fd; color: #1e1b4b; }
.oy-vp-turn-line { font-size: 12px; font-weight: 800; color: #f1f5f9; }
.oy-vp-turn-line .who { color: #fde68a; }
.oy-vp-log-panel { display: flex; flex-direction: column; min-height: 140px; flex: 1; overflow: hidden; }
.oy-vp-log-list { overflow-y: auto; flex: 1; display: flex; flex-direction: column; gap: 2px; padding-right: 3px; max-height: 420px; }
.oy-vp-log-row { font-size: 11px; line-height: 1.35; color: #cbd5e1; padding: 2px 3px; border-radius: 4px; }
.oy-vp-log-row:first-child { background: rgba(167, 139, 250, 0.1); }
.oy-vp-log-turn { font-family: var(--oy-font-mono); font-size: 9.5px; color: #64748b; margin-right: 4px; }
.oy-vp-log-actor { font-size: 9px; font-weight: 900; padding: 0 4px; border-radius: 4px; margin-right: 4px; }
.oy-vp-log-actor.p1 { background: rgba(56, 189, 248, 0.2); color: #7dd3fc; }
.oy-vp-log-actor.p2 { background: rgba(244, 63, 94, 0.2); color: #fda4af; }
.oy-vp-hint { font-size: 10px; color: #64748b; line-height: 1.4; margin-top: 5px; }

/* ---------- Action menu (context menu) ---------- */
.oy-vp-menu {
  position: fixed;
  z-index: 9100;
  min-width: calc(190px * var(--pz));
  max-width: calc(240px * var(--pz));
  max-height: calc(100vh - 16px);
  overflow-y: auto;
  padding: 4px;
  border-radius: 10px;
  background: rgba(15, 17, 32, 0.98);
  border: 1px solid rgba(203, 166, 247, 0.45);
  box-shadow: 0 16px 40px rgba(0, 0, 0, 0.7);
}
.oy-vp-menu-title { font-size: calc(11px * var(--pz)); font-weight: 800; color: #f5d0fe; padding: 4px 8px 5px; border-bottom: 1px solid rgba(255, 255, 255, 0.08); margin-bottom: 3px; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
.oy-vp-menu-item {
  display: block; width: 100%; text-align: left;
  font-size: calc(12px * var(--pz)); font-weight: 600; color: #e2e8f0;
  padding: calc(5px * var(--pz)) 8px; border-radius: 6px; border: 0; background: transparent; cursor: pointer;
}
.oy-vp-menu-item:hover, .oy-vp-menu-item:focus { background: rgba(167, 139, 250, 0.22); outline: none; }
.oy-vp-menu-sep { height: 1px; background: rgba(255, 255, 255, 0.08); margin: 3px 4px; }

/* ---------- Pending zone choice / target banner ---------- */
.oy-vp-banner {
  /* Sits over your own hand (never a zone-choice target) so the opponent's hand and
     every field zone stay visible while choosing. */
  position: absolute;
  left: 50%; bottom: 6px;
  /* Scaled with the side panels; a transform keeps the left: 50% centring intact. */
  transform: translateX(-50%) scale(var(--pz));
  transform-origin: bottom center;
  max-width: calc((100% - 8px) / var(--pz));
  z-index: 60;
  display: flex; gap: 6px; align-items: center;
  padding: 6px 10px;
  border-radius: 10px;
  background: rgba(15, 17, 32, 0.95);
  border: 1px solid #facc15;
  font-size: 12px; font-weight: 700; color: #fef9c3;
  box-shadow: 0 10px 30px rgba(0, 0, 0, 0.6);
  white-space: nowrap;
}
.oy-vp-banner > span { overflow: hidden; text-overflow: ellipsis; }

/* ---------- In-app confirm dialog ---------- */
.oy-vp-confirm {
  zoom: var(--pz);
  width: min(360px, calc(92vw / var(--pz)));
  padding: 14px;
  border-radius: 14px;
  background: #0f1222;
  border: 1px solid rgba(244, 63, 94, 0.5);
  box-shadow: 0 24px 60px rgba(0, 0, 0, 0.7);
}
.oy-vp-confirm-title { font-size: 14px; font-weight: 800; color: #f8fafc; margin-bottom: 6px; }
.oy-vp-confirm-text { font-size: 12px; color: #cbd5e1; line-height: 1.45; margin-bottom: 12px; }
.oy-vp-confirm-btns { display: flex; justify-content: flex-end; gap: 6px; }

/* ---------- Pile viewer (modal) ---------- */
.oy-vp-modal-backdrop {
  position: fixed; inset: 0; z-index: 9000;
  background: rgba(2, 6, 23, 0.72);
  display: flex; align-items: center; justify-content: center;
  padding: 16px;
}
.oy-vp-modal {
  zoom: var(--pz);
  width: min(980px, calc(96vw / var(--pz)));
  max-height: calc(88vh / var(--pz));
  display: flex; flex-direction: column;
  border-radius: 14px;
  background: #0f1222;
  border: 1px solid rgba(203, 166, 247, 0.35);
  box-shadow: 0 24px 60px rgba(0, 0, 0, 0.7);
}
.oy-vp-modal-header { display: flex; justify-content: space-between; align-items: center; gap: 8px; padding: 10px 12px; border-bottom: 1px solid rgba(255, 255, 255, 0.08); }
.oy-vp-modal-title { font-size: 14px; font-weight: 800; color: #f8fafc; }
.oy-vp-modal-body { padding: 10px 12px; overflow-y: auto; display: flex; flex-direction: column; gap: 8px; }
.oy-vp-modal-controls { display: flex; flex-wrap: wrap; gap: 5px; align-items: center; }
.oy-vp-modal-search { flex: 1; min-width: 160px; height: 28px; border-radius: 8px; border: 1px solid rgba(255, 255, 255, 0.16); background: rgba(2, 6, 23, 0.7); color: #f8fafc; padding: 0 8px; font-size: 12px; }
.oy-vp-modal-grid { display: grid; grid-template-columns: repeat(auto-fill, minmax(82px, 1fr)); gap: 8px; }
.oy-vp-modal-tile { display: flex; flex-direction: column; gap: 3px; align-items: center; }
.oy-vp-modal-tile .oy-vp-card { width: 82px; height: 120px; }
.oy-vp-modal-tile-name { font-size: 10px; color: #cbd5e1; max-width: 86px; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; text-align: center; }
.oy-vp-modal-note { padding: 7px 10px; border-radius: 10px; font-size: 11.5px; font-weight: 700; display: flex; justify-content: space-between; align-items: center; gap: 8px; }
.oy-vp-modal-note.warn { background: rgba(245, 158, 11, 0.14); border: 1px solid rgba(245, 158, 11, 0.5); color: #fde68a; }
.oy-vp-modal-note.info { background: rgba(56, 189, 248, 0.09); border: 1px solid rgba(56, 189, 248, 0.38); color: #7dd3fc; flex-direction: column; align-items: stretch; }

.oy-vp-toast {
  position: fixed; left: 50%; bottom: 24px; transform: translateX(-50%);
  z-index: 9200; padding: 7px 12px; border-radius: 9px;
  background: rgba(127, 29, 29, 0.95); color: #fff; font-size: 12px; font-weight: 700;
  box-shadow: 0 8px 24px rgba(0, 0, 0, 0.6);
}
</style>
"""


PLAYTEST_BOARD_JS = r"""
<script id="oy-visual-playtest-js">
(function () {
  if (window.OpenYuGiPlaytest) return;

  function escapeHtml(val) {
    if (val === null || val === undefined) return '';
    return String(val)
      .replace(/&/g, '&amp;')
      .replace(/</g, '&lt;')
      .replace(/>/g, '&gt;')
      .replace(/"/g, '&quot;')
      .replace(/'/g, '&#39;');
  }

  const CARD_BACK_SVG =
    '<svg viewBox="0 0 118 172" xmlns="http://www.w3.org/2000/svg" style="width:100%;height:100%;display:block;" aria-hidden="true">' +
      '<defs>' +
        '<linearGradient id="oyCbRim" x1="0" y1="0" x2="1" y2="1">' +
          '<stop offset="0%" stop-color="#c28e4c"/>' +
          '<stop offset="50%" stop-color="#8b5a2b"/>' +
          '<stop offset="100%" stop-color="#5c3617"/>' +
        '</linearGradient>' +
        '<radialGradient id="oyCbVortex" cx="50%" cy="50%" r="55%">' +
          '<stop offset="0%" stop-color="#0d080c"/>' +
          '<stop offset="42%" stop-color="#2b1414"/>' +
          '<stop offset="72%" stop-color="#6c3919"/>' +
          '<stop offset="100%" stop-color="#3c1e0c"/>' +
        '</radialGradient>' +
      '</defs>' +
      '<rect x="0" y="0" width="118" height="172" rx="6" fill="url(#oyCbRim)"/>' +
      '<rect x="5" y="5" width="108" height="162" rx="4" fill="#2b170b" stroke="#d9a566" stroke-width="1.4"/>' +
      '<rect x="9" y="9" width="100" height="154" rx="3" fill="url(#oyCbVortex)"/>' +
      '<ellipse cx="59" cy="86" rx="41" ry="63" fill="none" stroke="rgba(217,165,102,0.38)" stroke-width="1.5" stroke-dasharray="6 4"/>' +
      '<ellipse cx="59" cy="86" rx="32" ry="50" fill="none" stroke="rgba(180,104,45,0.48)" stroke-width="2"/>' +
      '<ellipse cx="59" cy="86" rx="22" ry="36" fill="#0b070b" stroke="#c28e4c" stroke-width="1.8"/>' +
      '<ellipse cx="59" cy="86" rx="14" ry="24" fill="none" stroke="rgba(245,194,119,0.28)" stroke-width="1"/>' +
    '</svg>';

  const FRAME_GLYPHS = {
    normal: '★', effect: '✦', ritual: '◈', fusion: '⬡', synchro: '✧',
    xyz: '✪', link: '⬢', spell: '❖', trap: '▲', token: '◎',
  };
  const FIELD_ZONES = ['MMZ', 'EMZ', 'STZ', 'FIELD_ZONE'];
  const ZONE_NAMES = {
    MAIN_DECK: 'Deck', EXTRA_DECK: 'Extra Deck', GY: 'Graveyard', BANISHED: 'Banished',
    HAND: 'Hand', MMZ: 'Monster Zone', STZ: 'Spell & Trap Zone', FIELD_ZONE: 'Field Zone', EMZ: 'Extra Monster Zone',
  };

  const S = {
    state: null,
    prevLp: { p1: null, p2: null },
    lpDelta: { p1: null, p2: null },
    lpInput: { p1: '', p2: '' },
    hoverCard: null,
    pinnedId: null,
    selectedId: null,
    menu: null,     // { kind: 'card'|'pile', cardId?, player?, zone?, x, y }
    viewer: null,   // { player, zone, query }
    pending: null,  // { mode: 'place'|'attack'|'attach', cardId, verb, targets: [...], label }
    dragCardId: null,
    toastTimer: null,
  };

  function dispatchAction(payload) {
    const root = document.getElementById('oy-playtest-root');
    if (!root) return;
    root.dispatchEvent(new CustomEvent('playtest_action', { detail: payload, bubbles: true }));
  }

  function toast(msg) {
    let el = document.getElementById('oy-vp-toast');
    if (!el) {
      el = document.createElement('div');
      el.id = 'oy-vp-toast';
      el.className = 'oy-vp-toast';
      document.body.appendChild(el);
    }
    el.textContent = msg;
    el.style.display = 'block';
    clearTimeout(S.toastTimer);
    S.toastTimer = setTimeout(function () { el.style.display = 'none'; }, 2600);
  }

  // ------------------------------------------------------------------
  // State lookup helpers
  // ------------------------------------------------------------------
  function allCards(st) {
    const out = [];
    if (!st) return out;
    (st.emz || []).forEach(function (c) { if (c) out.push(c); });
    ['p1', 'p2'].forEach(function (pid) {
      const p = st.players[pid];
      if (!p) return;
      (p.hand || []).forEach(function (c) { out.push(c); });
      (p.mmz || []).forEach(function (c) { if (c) out.push(c); });
      (p.stz || []).forEach(function (c) { if (c) out.push(c); });
      if (p.field_zone) out.push(p.field_zone);
      ['MAIN_DECK', 'EXTRA_DECK', 'GY', 'BANISHED'].forEach(function (z) {
        ((p.piles && p.piles[z]) || []).forEach(function (c) { out.push(c); });
      });
    });
    if (st.excavated) (st.excavated.cards || []).forEach(function (c) { out.push(c); });
    return out;
  }

  function findCard(st, id) {
    if (!st || !id) return null;
    const list = allCards(st);
    for (let i = 0; i < list.length; i++) if (list[i].id === id) return list[i];
    // Xyz materials
    for (let i = 0; i < list.length; i++) {
      const mats = list[i].xyz_materials || [];
      for (let j = 0; j < mats.length; j++) {
        if (mats[j].id === id) return Object.assign({ zone: 'XYZ_MATERIAL', owner: list[i].controller, controller: list[i].controller, kind: 'monster' }, mats[j]);
      }
    }
    return null;
  }

  function view(card) { return card && card.peek ? Object.assign({}, card, card.peek) : card; }
  function sideOf(card) {
    if (!card) return 'p1';
    if (FIELD_ZONES.indexOf(card.zone) !== -1 || card.zone === 'HAND') return card.controller;
    return card.owner;
  }
  function zoneShort(zone, slot) {
    if (zone === 'MMZ') return 'M' + (slot + 1);
    if (zone === 'STZ') return 'S' + (slot + 1);
    if (zone === 'EMZ') return 'EMZ ' + (slot + 1);
    return ZONE_NAMES[zone] || zone;
  }

  // ------------------------------------------------------------------
  // Card rendering
  // ------------------------------------------------------------------
  function statLine(c) {
    if (c.atk === null || c.atk === undefined) return '';
    if (c.frame === 'link' || (c.def_ === null || c.def_ === undefined)) return c.atk + (c.linkval ? ' / L' + c.linkval : '');
    return c.atk + ' / ' + c.def_;
  }

  function renderFrame(c) {
    const frame = c.frame || 'effect';
    const stats = statLine(c) || String(c.api_type || frame).toUpperCase();
    return (
      '<div class="oy-vp-card-frame frame-' + escapeHtml(frame) + '">' +
        '<div class="oy-vp-frame-title">' + escapeHtml(c.name) + '</div>' +
        '<div class="oy-vp-frame-artbox">' + (FRAME_GLYPHS[frame] || '✦') + '</div>' +
        '<div class="oy-vp-frame-stats">' + escapeHtml(stats) + '</div>' +
      '</div>'
    );
  }

  function renderFace(c, showFace, large) {
    if (!showFace) return CARD_BACK_SVG;
    const src = (large && c.img_large) ? c.img_large : c.img;
    if (src) {
      return (
        '<img class="oy-vp-card-art" src="' + escapeHtml(src) + '" alt="' + escapeHtml(c.name) + '" ' +
          'data-fb="' + escapeHtml(c.fallback_img || '') + '" loading="lazy" ' +
          'onerror="window.OpenYuGiPlaytest.onImgError(this)"/>' +
        '<div class="oy-vp-img-fallback" style="display:none;width:100%;height:100%;">' + renderFrame(c) + '</div>'
      );
    }
    return renderFrame(c);
  }

  function isTarget(card) {
    const p = S.pending;
    if (!p || (p.mode !== 'attack' && p.mode !== 'attach')) return false;
    return p.targets.indexOf(card.id) !== -1;
  }

  function renderCard(card, opts) {
    opts = opts || {};
    const hidden = !!card.hidden || !!card.face_down;
    const cls = ['oy-vp-card'];
    if (card.is_def && !opts.flat) cls.push('is-def');
    if (card.xyz_count > 0) cls.push('has-xyz');
    if (S.selectedId === card.id) cls.push('selected');
    if (isTarget(card)) cls.push('oy-vp-target-card');

    let badges = '';
    if (card.xyz_count > 0) badges += '<span class="oy-vp-badge xyz">' + card.xyz_count + ' mat</span>';
    if (card.total_counters > 0) badges += '<span class="oy-vp-badge ctr">●' + card.total_counters + '</span>';
    if (card.is_token) badges += '<span class="oy-vp-badge tok">TKN</span>';
    if (hidden && FIELD_ZONES.indexOf(card.zone) !== -1) badges += '<span class="oy-vp-badge fd">SET</span>';

    let atkBar = '';
    if (!hidden && (card.zone === 'MMZ' || card.zone === 'EMZ') && statLine(card)) {
      atkBar = '<div class="oy-vp-atk-bar">' + escapeHtml(statLine(card)) + '</div>';
    }
    const label = escapeHtml(card.accessible_label || card.name || 'Card');
    return (
      '<div role="button" tabindex="0" class="' + cls.join(' ') + '" draggable="true" data-card-id="' + escapeHtml(card.id) + '" ' +
        'title="' + label + '" aria-label="' + label + '">' +
        '<div class="oy-vp-card-inner">' + renderFace(card, !hidden, false) +
          (badges ? '<div class="oy-vp-badge-stack">' + badges + '</div>' : '') + atkBar +
        '</div>' +
      '</div>'
    );
  }

  function placeTargetAttr(player, zone, slot) {
    const p = S.pending;
    if (!p || p.mode !== 'place') return '';
    for (let i = 0; i < p.targets.length; i++) {
      const t = p.targets[i];
      if ((t.player === player || zone === 'EMZ') && t.zone === zone && (t.slot === slot || (t.slot === null && slot === null))) return ' oy-vp-target';
    }
    return '';
  }

  function renderSlot(st, player, zone, slot, card, code, extraCls) {
    const side = player === st.bottom_player ? 'bottom-side' : 'top-side';
    const cls = 'oy-vp-slot ' + side + ' ' + (extraCls || '') + placeTargetAttr(player, zone, slot);
    const slotAttr = (slot !== null && slot !== undefined) ? ' data-drop-slot="' + slot + '"' : '';
    const inner = card ? renderCard(card) : '<span class="oy-vp-slot-code">' + escapeHtml(code) + '</span>';
    return '<div class="' + cls + '" data-drop-player="' + player + '" data-drop-zone="' + zone + '"' + slotAttr + '>' + inner + '</div>';
  }

  function pileDepth(count) {
    if (count <= 0) return 'none';
    if (count <= 5) return '2px 2px 0 rgba(194,142,76,0.5)';
    if (count <= 20) return '2px 2px 0 rgba(194,142,76,0.55), 4px 4px 0 rgba(92,54,23,0.75)';
    return '2px 2px 0 rgba(194,142,76,0.6), 4px 4px 0 rgba(120,72,30,0.8), 6px 6px 0 rgba(60,30,12,0.9)';
  }

  function renderPile(st, player, zone, label) {
    const board = st.players[player];
    const cards = (board.piles && board.piles[zone]) || [];
    const count = cards.length;
    const top = cards[0];
    let face = '';
    if (count > 0) {
      const showTop = (zone === 'GY' || zone === 'BANISHED') && top && !top.hidden && !top.face_down;
      face = showTop ? renderFace(top, true, false) : CARD_BACK_SVG;
    }
    const deckOut = zone === 'MAIN_DECK' && count === 0 && !(st.is_solo && player === 'p2');
    const cls = 'oy-vp-pile' + (count === 0 ? ' empty' : '') + (deckOut ? ' deck-out' : '');
    const who = player === st.bottom_player ? 'Your' : "Opponent's";
    return (
      '<button type="button" class="' + cls + '" data-pile-player="' + player + '" data-pile-zone="' + zone + '" ' +
        'data-drop-player="' + player + '" data-drop-zone="' + zone + '" ' +
        'aria-label="' + escapeHtml(who + ' ' + (ZONE_NAMES[zone] || zone) + ': ' + count + ' cards') + '">' +
        '<span class="oy-vp-pile-label">' + escapeHtml(label) + '</span>' +
        '<div class="oy-vp-pile-face" style="--pile-depth:' + pileDepth(count) + ';">' + face + '</div>' +
        '<span class="oy-vp-pile-count">' + count + '</span>' +
      '</button>'
    );
  }

  function renderLpChip(st, player, pos) {
    const b = st.players[player];
    const active = st.active_player === player ? ' active' : '';
    return (
      '<div class="oy-vp-mid' + active + '">' +
        (pos === 'top' ? '<div class="oy-vp-lp-chip-name">' + escapeHtml(player.toUpperCase() + ' · ' + b.deck_name) + '</div>' : '') +
        '<div class="oy-vp-lp-chip ' + pos + '" aria-label="' + escapeHtml(player.toUpperCase() + ' Life Points ' + b.lp) + '">' + b.lp + '</div>' +
        (pos === 'bottom' ? '<div class="oy-vp-lp-chip-name">' + escapeHtml(player.toUpperCase() + ' · ' + b.deck_name) + '</div>' : '') +
      '</div>'
    );
  }

  function renderMat(st) {
    const top = st.top_player;
    const bot = st.bottom_player;
    const T = st.players[top];
    const B = st.players[bot];
    let html = '';
    // Row 1: opponent back row (mirrored): Deck | S5..S1 | Extra
    html += renderPile(st, top, 'MAIN_DECK', 'Deck');
    for (let i = 4; i >= 0; i--) html += renderSlot(st, top, 'STZ', i, T.stz[i], 'S' + (i + 1), 'st-zone');
    html += renderPile(st, top, 'EXTRA_DECK', 'Extra');
    // Row 2: opponent monsters (mirrored): GY | M5..M1 | Field
    html += renderPile(st, top, 'GY', 'GY');
    for (let i = 4; i >= 0; i--) html += renderSlot(st, top, 'MMZ', i, T.mmz[i], 'M' + (i + 1), '');
    html += renderSlot(st, top, 'FIELD_ZONE', null, T.field_zone, 'Field', 'field-zone');
    // Row 3: shared Extra Monster Zones, phase indicator, banished piles, LP
    const emzL = bot === 'p2' ? 1 : 0;
    const emzR = 1 - emzL;
    html += renderPile(st, top, 'BANISHED', 'Banish');
    html += renderLpChip(st, top, 'top');
    html += renderSlot(st, bot, 'EMZ', emzL, st.emz[emzL], 'EMZ', 'emz-zone');
    html +=
      '<div class="oy-vp-mid" aria-label="Turn ' + st.turn + ', ' + escapeHtml((st.phase_names || {})[st.phase] || st.phase) + '">' +
        '<div class="oy-vp-turn-small">Turn ' + st.turn + '</div>' +
        '<div class="oy-vp-phase-big">' + escapeHtml((st.phase_labels || {})[st.phase] || st.phase) + '</div>' +
        '<div class="oy-vp-turn-small">' + escapeHtml(st.active_player.toUpperCase()) + "'s turn</div>" +
      '</div>';
    html += renderSlot(st, bot, 'EMZ', emzR, st.emz[emzR], 'EMZ', 'emz-zone');
    html += renderLpChip(st, bot, 'bottom');
    html += renderPile(st, bot, 'BANISHED', 'Banish');
    // Row 4: your monsters: Field | M1..M5 | GY
    html += renderSlot(st, bot, 'FIELD_ZONE', null, B.field_zone, 'Field', 'field-zone');
    for (let i = 0; i < 5; i++) html += renderSlot(st, bot, 'MMZ', i, B.mmz[i], 'M' + (i + 1), '');
    html += renderPile(st, bot, 'GY', 'GY');
    // Row 5: your back row: Extra | S1..S5 | Deck
    html += renderPile(st, bot, 'EXTRA_DECK', 'Extra');
    for (let i = 0; i < 5; i++) html += renderSlot(st, bot, 'STZ', i, B.stz[i], 'S' + (i + 1), 'st-zone');
    html += renderPile(st, bot, 'MAIN_DECK', 'Deck');
    return '<div class="oy-vp-mat">' + html + '</div>';
  }

  function renderHand(st, player, pos) {
    const hand = st.players[player].hand || [];
    const n = hand.length;
    const overlap = n > 9 ? -0.45 : (n > 6 ? -0.25 : 0.04);
    let cards = '';
    const mid = (n - 1) / 2;
    for (let i = 0; i < n; i++) {
      const rot = (i - mid) * (pos === 'bottom' ? 1.6 : -1.2);
      cards +=
        '<div class="oy-vp-hand-slot" style="--fan-rot:' + rot.toFixed(1) + 'deg;--fan-overlap:calc(var(--cw) * ' + overlap + ');z-index:' + (i + 1) + ';">' +
          renderCard(hand[i], { flat: true }) +
        '</div>';
    }
    if (!n) cards = '<span class="oy-vp-hand-empty">No cards in hand</span>';
    const who = pos === 'bottom' ? 'Your hand' : "Opponent's hand";
    return (
      '<div class="oy-vp-hand ' + pos + '" data-drop-player="' + player + '" data-drop-zone="HAND" aria-label="' + who + '">' +
        '<span class="oy-vp-hand-label">' + escapeHtml(player.toUpperCase()) + ' · ' + n + '</span>' + cards +
      '</div>'
    );
  }

  function renderBanner() {
    const p = S.pending;
    if (!p) return '';
    const extra = p.mode === 'attack' ? '<button type="button" class="oy-vp-btn primary" data-ui="direct-attack">Direct attack</button>' : '';
    return (
      '<div class="oy-vp-banner" role="status"><span>' + escapeHtml(p.label) + '</span>' + extra +
        '<button type="button" class="oy-vp-btn" data-ui="cancel-pending">Cancel (Esc)</button>' +
      '</div>'
    );
  }

  // ------------------------------------------------------------------
  // Preview panel
  // ------------------------------------------------------------------
  function previewCard(st) {
    if (S.hoverCard) {
      const fresh = findCard(st, S.hoverCard.id);
      if (fresh) return fresh;
    }
    if (S.pinnedId) return findCard(st, S.pinnedId);
    return null;
  }

  function levelChip(v) {
    if (v.frame === 'link' || v.linkval) return v.linkval ? 'LINK-' + v.linkval : '';
    if (v.level === null || v.level === undefined || v.level === 0) return '';
    return (v.frame === 'xyz' ? 'Rank ' : 'Level ') + v.level;
  }

  function typeLine(v) {
    if (v.typeline && v.typeline.length) return '[' + v.typeline.join(' / ') + ']';
    if (v.kind === 'spell' || v.kind === 'field_spell' || v.kind === 'trap') {
      return (v.race ? v.race + ' ' : '') + (v.api_type || '');
    }
    return [v.race, v.api_type].filter(Boolean).join(' / ');
  }

  function renderPreviewInner(st, card) {
    if (!card) {
      return (
        '<div class="oy-vp-pv-card"><div class="oy-vp-pv-art">' + CARD_BACK_SVG + '</div>' +
        '<div><div class="oy-vp-pv-name">Card preview</div>' +
        '<div class="oy-vp-pv-desc">Hover or click any card to see its artwork, type line, stats and effect text. Click a card for its actions; click a Deck, GY, Banished or Extra Deck pile to browse it.</div></div></div>'
      );
    }
    const pos = card.zone === 'XYZ_MATERIAL' ? 'Xyz material' : (zoneShort(card.zone, card.slot_index) +
      (FIELD_ZONES.indexOf(card.zone) !== -1 ? ' · ' + (card.face_down ? 'face-down' : 'face-up') + (card.zone === 'MMZ' || card.zone === 'EMZ' ? (card.is_def ? ' DEF' : ' ATK') : '') : ''));
    const status = escapeHtml((card.controller || '').toUpperCase() + ' · ' + pos);
    if ((card.hidden || card.face_down) && !card.peek) {
      return (
        '<div class="oy-vp-pv-card"><div class="oy-vp-pv-art">' + CARD_BACK_SVG + '</div>' +
        '<div><div class="oy-vp-pv-name">' + escapeHtml(card.accessible_label || 'Hidden card') + '</div>' +
        '<div class="oy-vp-pv-status">' + status + '</div></div></div>'
      );
    }
    const v = view(card);
    const chips = [];
    if (v.attribute) chips.push('<span class="oy-vp-pv-chip">' + escapeHtml(v.attribute) + '</span>');
    const lvl = levelChip(v);
    if (lvl) chips.push('<span class="oy-vp-pv-chip lvl">' + escapeHtml(lvl) + '</span>');
    if (v.scale !== null && v.scale !== undefined) chips.push('<span class="oy-vp-pv-chip">Scale ' + escapeHtml(v.scale) + '</span>');
    if (v.atk !== null && v.atk !== undefined) chips.push('<span class="oy-vp-pv-chip atk">ATK ' + escapeHtml(v.atk) + '</span>');
    if (v.def_ !== null && v.def_ !== undefined && v.frame !== 'link') chips.push('<span class="oy-vp-pv-chip def">DEF ' + escapeHtml(v.def_) + '</span>');

    let mats = '';
    const matList = card.xyz_materials || [];
    if (matList.length) {
      mats = '<div class="oy-vp-pv-mats"><div class="oy-vp-panel-title">Xyz materials (' + matList.length + ')</div>' +
        matList.map(function (m) {
          return '<div class="oy-vp-pv-mat"><span data-card-id="' + escapeHtml(m.id) + '">' + escapeHtml(m.name) + '</span>' +
            '<button type="button" class="oy-vp-btn" data-ui="detach" data-mat-id="' + escapeHtml(m.id) + '">Detach</button></div>';
        }).join('') + '</div>';
    }
    return (
      '<div class="oy-vp-pv-card">' +
        '<div class="oy-vp-pv-art">' + renderFace(v, true, true) + '</div>' +
        '<div style="min-width:0;">' +
          '<div class="oy-vp-pv-name">' + escapeHtml(v.name) + (card.peek ? ' <span class="oy-vp-pv-chip">face-down</span>' : '') + '</div>' +
          '<div class="oy-vp-pv-type">' + escapeHtml(typeLine(v)) + '</div>' +
          (chips.length ? '<div class="oy-vp-pv-stats">' + chips.join('') + '</div>' : '') +
          '<div class="oy-vp-pv-status">' + status + '</div>' +
          (v.desc ? '<div class="oy-vp-pv-desc">' + escapeHtml(v.desc) + '</div>' : '') +
          mats +
        '</div>' +
      '</div>'
    );
  }

  function renderPreview(st) {
    return '<aside class="oy-vp-preview oy-vp-panel" aria-label="Card preview"><div id="oy-vp-preview-slot">' + renderPreviewInner(st, previewCard(st)) + '</div></aside>';
  }

  // ------------------------------------------------------------------
  // Side panel: LP, turn & phase, controls, log
  // ------------------------------------------------------------------
  function renderLpBlock(st, player) {
    const b = st.players[player];
    const active = st.active_player === player ? ' active' : '';
    const d = S.lpDelta[player];
    const delta = (d && d.val && (Date.now() - d.ts) < 1400)
      ? '<span class="oy-vp-lp-delta ' + (d.val > 0 ? 'pos' : 'neg') + '">' + (d.val > 0 ? '+' : '') + d.val + '</span>' : '';
    const who = player === st.bottom_player ? 'You' : 'Opponent';
    return (
      '<div class="oy-vp-lp ' + player + active + '">' +
        '<div class="oy-vp-lp-who"><span class="tag">' + player.toUpperCase() + '</span>' + escapeHtml(who + ' · ' + b.deck_name) + '</div>' +
        '<div class="oy-vp-lp-val">' + delta + b.lp + '</div>' +
        '<div class="oy-vp-lp-row">' +
          '<button type="button" class="oy-vp-btn neg" data-ui="lp-minus" data-player="' + player + '" title="Subtract the amount from ' + player.toUpperCase() + ' LP">−</button>' +
          '<input class="oy-vp-lp-input" id="oy-vp-lp-input-' + player + '" type="number" min="0" step="50" inputmode="numeric" placeholder="Amount" aria-label="' + player.toUpperCase() + ' Life Point amount" value="' + escapeHtml(S.lpInput[player]) + '"/>' +
          '<button type="button" class="oy-vp-btn pos" data-ui="lp-plus" data-player="' + player + '" title="Add the amount to ' + player.toUpperCase() + ' LP">+</button>' +
          '<button type="button" class="oy-vp-btn" data-act="lp_half" data-player="' + player + '" title="Halve LP">½</button>' +
        '</div>' +
      '</div>'
    );
  }

  function renderSide(st) {
    const bot = st.bottom_player;
    const top = st.top_player;
    const deckEmpty = (st.players[bot].counts.main_deck || 0) === 0;
    const phases = (st.phase_order || []).map(function (ph) {
      const lbl = (st.phase_labels || {})[ph] || ph;
      const name = (st.phase_names || {})[ph] || ph;
      return '<button type="button" class="oy-vp-phase' + (st.phase === ph ? ' active' : '') + '" data-act="set_phase" data-phase="' + escapeHtml(ph) + '" title="' + escapeHtml(name) + '" aria-pressed="' + (st.phase === ph) + '">' + escapeHtml(lbl) + '</button>';
    }).join('');
    const logs = (st.log || []).map(function (e) {
      const actor = e.actor ? '<span class="oy-vp-log-actor ' + e.actor + '">' + e.actor.toUpperCase() + '</span>' : '';
      return '<div class="oy-vp-log-row"><span class="oy-vp-log-turn">' + escapeHtml(e.turn_label) + '</span>' + actor + escapeHtml(e.message) + '</div>';
    }).join('') || '<div class="oy-vp-hint">No actions yet.</div>';
    return (
      '<aside class="oy-vp-side" aria-label="Duel controls">' +
        '<div class="oy-vp-panel">' + renderLpBlock(st, top) + renderLpBlock(st, bot) + '</div>' +
        '<div class="oy-vp-panel">' +
          '<div class="oy-vp-turn-line">Turn ' + st.turn + ' · <span class="who">' + escapeHtml(st.active_player.toUpperCase()) + '</span> · ' + escapeHtml((st.phase_names || {})[st.phase] || st.phase) + '</div>' +
          '<div class="oy-vp-phases">' + phases + '</div>' +
          '<div class="oy-vp-btn-grid" style="grid-template-columns:1fr 1fr;">' +
            '<button type="button" class="oy-vp-btn primary" data-act="next_phase" title="Space">Next phase</button>' +
            '<button type="button" class="oy-vp-btn" data-act="next_turn">End turn</button>' +
          '</div>' +
        '</div>' +
        '<div class="oy-vp-panel">' +
          '<div class="oy-vp-panel-title">' + escapeHtml(bot.toUpperCase()) + ' controls</div>' +
          '<div class="oy-vp-btn-grid">' +
            '<button type="button" class="oy-vp-btn primary" data-act="draw" data-player="' + bot + '" title="D" ' + (deckEmpty ? 'disabled' : '') + '>Draw</button>' +
            '<button type="button" class="oy-vp-btn" data-act="shuffle" data-player="' + bot + '" ' + (deckEmpty ? 'disabled' : '') + '>Shuffle</button>' +
            '<button type="button" class="oy-vp-btn" data-act="new_hand" data-player="' + bot + '" title="Shuffle the hand into the Deck and draw 5">New hand</button>' +
            '<button type="button" class="oy-vp-btn" data-act="spawn_token" data-player="' + bot + '">Token</button>' +
            '<button type="button" class="oy-vp-btn" data-act="undo" title="Z" ' + (st.can_undo ? '' : 'disabled') + '>Undo</button>' +
            '<button type="button" class="oy-vp-btn" data-act="redo" title="Y" ' + (st.can_redo ? '' : 'disabled') + '>Redo</button>' +
            '<button type="button" class="oy-vp-btn" data-act="flip_coin">Coin' + (st.last_coin ? ': ' + escapeHtml(st.last_coin[0]) : '') + '</button>' +
            '<button type="button" class="oy-vp-btn" data-act="roll_die">Die' + (st.last_die ? ': ' + escapeHtml(st.last_die) : '') + '</button>' +
            '<button type="button" class="oy-vp-btn danger" data-act="reset_duel" title="Restart the duel with fresh 5-card hands">Reset duel</button>' +
          '</div>' +
          '<div class="oy-vp-hint">Keys: D draw · Space next phase · Z/Y undo/redo · on a selected card: F flip, P position, G GY, B banish, H hand · Esc cancel.</div>' +
        '</div>' +
        '<div class="oy-vp-panel oy-vp-log-panel">' +
          '<div class="oy-vp-panel-title">Action log <button type="button" class="oy-vp-btn" data-act="clear_log" style="height:20px;font-size:10px;">Clear</button></div>' +
          '<div class="oy-vp-log-list" id="oy-vp-log-list" aria-live="polite">' + logs + '</div>' +
        '</div>' +
      '</aside>'
    );
  }

  // ------------------------------------------------------------------
  // Context-sensitive action menus (dueling-simulator style)
  // ------------------------------------------------------------------
  function freeSlots(st, player, zone) {
    const out = [];
    if (zone === 'EMZ') {
      (st.emz || []).forEach(function (c, i) { if (!c) out.push({ player: player, zone: 'EMZ', slot: i }); });
      return out;
    }
    if (zone === 'FIELD_ZONE') return [{ player: player, zone: 'FIELD_ZONE', slot: null }];
    const list = st.players[player][zone === 'MMZ' ? 'mmz' : 'stz'];
    list.forEach(function (c, i) { if (!c) out.push({ player: player, zone: zone, slot: i }); });
    return out;
  }

  function cardMenuItems(st, card) {
    const items = [];
    const z = card.zone;
    const kind = card.kind || 'monster';
    const fd = !!card.face_down;
    const isMonsterKind = kind === 'monster' || kind === 'extra_monster' || kind === 'token' || kind === 'hidden';
    const isST = kind === 'spell' || kind === 'field_spell' || kind === 'trap';
    function add(label, spec) { items.push(Object.assign({ label: label }, spec)); }
    function sep() { if (items.length && items[items.length - 1] !== 'sep') items.push('sep'); }
    const pend = card.is_pendulum;

    if (z === 'XYZ_MATERIAL') {
      add('Detach to GY', { act: 'detach', zone: 'GY' });
      add('Detach to hand', { act: 'detach', zone: 'HAND' });
      add('Detach and banish', { act: 'detach', zone: 'BANISHED' });
      return items;
    }

    if (z === 'HAND') {
      if (isMonsterKind && kind !== 'hidden') {
        add('Normal Summon', { verb: 'normal_summon', place: ['MMZ'] });
        add('Set', { verb: 'set_monster', place: ['MMZ'] });
        add('Special Summon ATK', { verb: 'special_summon_atk', place: ['MMZ', 'EMZ'] });
        add('Special Summon DEF', { verb: 'special_summon_def', place: ['MMZ', 'EMZ'] });
        if (!pend && kind !== 'token') add('Activate', { verb: 'activate' });
        if (pend) add('Activate as Pendulum Scale', { verb: 'activate', place: ['STZ'], pendulum: true });
      }
      if (kind === 'spell' || kind === 'field_spell') {
        add('Activate', { verb: 'activate', place: [kind === 'field_spell' ? 'FIELD_ZONE' : 'STZ'] });
        add('Set', { verb: 'set_st', place: [kind === 'field_spell' ? 'FIELD_ZONE' : 'STZ'] });
      }
      if (kind === 'trap') {
        add('Set', { verb: 'set_st', place: ['STZ'] });
        add('Activate', { verb: 'activate', place: ['STZ'] });
      }
      sep();
      add('Send to GY', { verb: 'to_gy' });
      add('Banish', { verb: 'banish' });
      add('Banish face-down', { verb: 'banish_fd' });
      add('To top of Deck', { verb: 'deck_top' });
      add('To bottom of Deck', { verb: 'deck_bottom' });
      if (kind === 'extra_monster') add('To Extra Deck', { verb: 'to_extra' });
      return items;
    }

    if (z === 'MMZ' || z === 'EMZ') {
      if (fd) {
        add('Flip Summon', { verb: 'flip_summon' });
        add('Flip face-up (DEF)', { verb: 'flip_face_up' });
      } else {
        add('Attack', { special: 'attack' });
        add('Set face-down', { verb: 'flip_face_down' });
      }
      if (!fd) add(card.is_def ? 'Change to ATK Position' : 'Change to DEF Position', { verb: 'change_position' });
      add('Move to another zone', { verb: 'move_zone', place: ['MMZ', 'EMZ'], exclude: card.id });
      if (!card.is_token) add('Attach as Xyz material…', { special: 'attach' });
      if (card.xyz_count > 0) add('Detach 1 material', { act: 'detach_last' });
      sep();
      add('Add counter', { act: 'counter', delta: 1 });
      if (card.total_counters > 0) add('Remove counter', { act: 'counter', delta: -1 });
      sep();
      if (card.is_token) {
        add('Remove token', { act: 'remove_token' });
        return items;
      }
      add('Send to GY', { verb: 'to_gy' });
      add('Banish', { verb: 'banish' });
      add('Banish face-down', { verb: 'banish_fd' });
      add('Return to hand', { verb: 'to_hand' });
      if (kind === 'extra_monster') add('Return to Extra Deck', { verb: 'to_extra' });
      add('To top of Deck', { verb: 'deck_top' });
      add('To bottom of Deck', { verb: 'deck_bottom' });
      return items;
    }

    if (z === 'STZ' || z === 'FIELD_ZONE') {
      if (fd) add('Activate', { verb: 'activate' });
      else add('Set face-down', { verb: 'flip_face_down' });
      if (pend && !fd) {
        add('Special Summon ATK', { verb: 'special_summon_atk', place: ['MMZ', 'EMZ'] });
        add('Special Summon DEF', { verb: 'special_summon_def', place: ['MMZ', 'EMZ'] });
      }
      if (z === 'STZ') add('Move to another zone', { verb: 'move_zone', place: ['STZ'], exclude: card.id });
      sep();
      add('Add counter', { act: 'counter', delta: 1 });
      if (card.total_counters > 0) add('Remove counter', { act: 'counter', delta: -1 });
      sep();
      add('Send to GY', { verb: 'to_gy' });
      add('Banish', { verb: 'banish' });
      add('Banish face-down', { verb: 'banish_fd' });
      add('Return to hand', { verb: 'to_hand' });
      add('To top of Deck', { verb: 'deck_top' });
      add('To bottom of Deck', { verb: 'deck_bottom' });
      if (kind === 'extra_monster') add('Return to Extra Deck', { verb: 'to_extra' });
      return items;
    }

    // Piles: Deck / Extra Deck / GY / Banished (from the pile viewer)
    if (z !== 'HAND') {
      if (z !== 'EXTRA_DECK') add('Add to hand', { verb: 'to_hand' });
      if (isMonsterKind) {
        add('Special Summon ATK', { verb: 'special_summon_atk', place: ['MMZ', 'EMZ'] });
        add('Special Summon DEF', { verb: 'special_summon_def', place: ['MMZ', 'EMZ'] });
        if (z !== 'EXTRA_DECK') add('Set (monster)', { verb: 'set_monster', place: ['MMZ'] });
      }
      if (isST || kind === 'hidden') {
        add('Activate', { verb: 'activate', place: [kind === 'field_spell' ? 'FIELD_ZONE' : 'STZ'] });
        add('Set', { verb: 'set_st', place: [kind === 'field_spell' ? 'FIELD_ZONE' : 'STZ'] });
      }
      if (pend && z === 'EXTRA_DECK') add('Activate as Pendulum Scale', { verb: 'activate', place: ['STZ'], pendulum: true });
      if (isMonsterKind && !card.is_token && kind !== 'hidden') add('Attach as Xyz material…', { special: 'attach' });
      sep();
      if (z !== 'GY') add('Send to GY', { verb: 'to_gy' });
      if (z !== 'BANISHED') add('Banish', { verb: 'banish' });
      if (z !== 'BANISHED' || !fd) add('Banish face-down', { verb: 'banish_fd' });
      if (kind === 'extra_monster' && z !== 'EXTRA_DECK') add('Return to Extra Deck', { verb: 'to_extra' });
      if (kind !== 'extra_monster') {
        add('To top of Deck', { verb: 'deck_top' });
        add('To bottom of Deck', { verb: 'deck_bottom' });
      }
    }
    return items;
  }

  function pileMenuItems(st, player, zone) {
    if (zone !== 'MAIN_DECK') return [];
    const empty = (st.players[player].counts.main_deck || 0) === 0;
    const items = [
      { label: 'Draw', act: 'draw', disabled: empty },
      { label: 'View Deck', act: 'view' },
      { label: 'Shuffle', act: 'shuffle', disabled: empty },
      'sep',
      { label: 'Send top card to GY', act: 'mill', disabled: empty },
      { label: 'Banish top card', act: 'top_verb', verb: 'banish', disabled: empty },
      { label: 'Banish top card face-down', act: 'top_verb', verb: 'banish_fd', disabled: empty },
      { label: 'Excavate top 3', act: 'excavate', disabled: empty },
      'sep',
      { label: 'New hand (5)', act: 'new_hand' },
    ];
    return items;
  }

  function renderMenu(st) {
    const m = S.menu;
    if (!m || !st) return '';
    let title = '';
    let items = [];
    if (m.kind === 'card') {
      const card = findCard(st, m.cardId);
      if (!card) return '';
      const v = view(card);
      title = (card.hidden && !card.peek ? (card.accessible_label || 'Hidden card') : v.name) + ' · ' + (card.zone === 'XYZ_MATERIAL' ? 'material' : zoneShort(card.zone, card.slot_index));
      items = cardMenuItems(st, card);
    } else {
      title = m.player.toUpperCase() + ' ' + (ZONE_NAMES[m.zone] || m.zone);
      items = pileMenuItems(st, m.player, m.zone);
    }
    S.menuItems = items;
    const body = items.map(function (it, idx) {
      if (it === 'sep') return '<div class="oy-vp-menu-sep"></div>';
      return '<button type="button" role="menuitem" class="oy-vp-menu-item" data-menu-idx="' + idx + '"' + (it.disabled ? ' disabled' : '') + '>' + escapeHtml(it.label) + '</button>';
    }).join('');
    const mountEl = document.getElementById('oy-playtest-board-mount');
    const pz = (mountEl && parseFloat(mountEl.style.getPropertyValue('--pz'))) || 1;
    const w = 240 * pz;
    const est = (30 + items.length * 27) * pz;
    const left = Math.max(8, Math.min(window.innerWidth - w - 8, m.x));
    const top = Math.max(8, Math.min(window.innerHeight - Math.min(est, window.innerHeight - 16) - 8, m.y));
    return (
      '<div class="oy-vp-menu" role="menu" aria-label="' + escapeHtml(title) + ' actions" style="left:' + left + 'px;top:' + top + 'px;">' +
        '<div class="oy-vp-menu-title">' + escapeHtml(title) + '</div>' + body +
      '</div>'
    );
  }

  function runMenuItem(st, it) {
    const m = S.menu;
    S.menu = null;
    if (!m || !it || it === 'sep' || it.disabled) { renderAll(); return; }
    if (m.kind === 'pile') {
      const pl = m.player;
      if (it.act === 'view') {
        openViewer(pl, 'MAIN_DECK');
      } else if (it.act === 'draw') {
        dispatchAction({ action: 'draw', player: pl, count: 1 });
      } else if (it.act === 'shuffle') {
        dispatchAction({ action: 'shuffle', player: pl });
      } else if (it.act === 'mill') {
        dispatchAction({ action: 'mill', player: pl, count: 1 });
      } else if (it.act === 'top_verb') {
        const topCard = (st.players[pl].piles.MAIN_DECK || [])[0];
        if (topCard) dispatchAction({ action: 'play', instance_id: topCard.id, verb: it.verb });
      } else if (it.act === 'excavate') {
        dispatchAction({ action: 'excavate', player: pl, count: 3 });
        S.viewer = { player: pl, zone: 'MAIN_DECK', query: '' };
      } else if (it.act === 'new_hand') {
        dispatchAction({ action: 'new_hand', player: pl, size: 5 });
      }
      renderAll();
      return;
    }
    const card = findCard(st, m.cardId);
    if (!card) { renderAll(); return; }
    if (it.special === 'attack') {
      const opp = card.controller === 'p1' ? 'p2' : 'p1';
      const targets = [];
      (st.players[opp].mmz || []).forEach(function (c) { if (c) targets.push(c.id); });
      (st.emz || []).forEach(function (c) { if (c && c.controller === opp) targets.push(c.id); });
      beginPending({ mode: 'attack', cardId: card.id, targets: targets, zone: card.zone, slot: card.slot_index, label: 'Choose an attack target for ' + view(card).name });
    } else if (it.special === 'attach') {
      const targets = [];
      ['p1', 'p2'].forEach(function (pid) { (st.players[pid].mmz || []).forEach(function (c) { if (c && c.id !== card.id && !c.is_token) targets.push(c.id); }); });
      (st.emz || []).forEach(function (c) { if (c && c.id !== card.id && !c.is_token) targets.push(c.id); });
      if (!targets.length) { toast('No monster on the field to attach to.'); }
      else beginPending({ mode: 'attach', cardId: card.id, targets: targets, zone: card.zone, slot: card.slot_index, label: 'Choose the Xyz Monster to attach ' + (view(card).name || 'the card') + ' to' });
    } else if (it.act === 'counter') {
      dispatchAction({ action: 'adjust_counters', instance_id: card.id, delta: it.delta });
    } else if (it.act === 'remove_token') {
      dispatchAction({ action: 'remove_token', instance_id: card.id });
    } else if (it.act === 'detach_last') {
      const mats = card.xyz_materials || [];
      if (mats.length) dispatchAction({ action: 'detach_material', material_id: mats[mats.length - 1].id, target_zone: 'GY' });
    } else if (it.act === 'detach') {
      dispatchAction({ action: 'detach_material', material_id: card.id, target_zone: it.zone });
    } else if (it.verb && it.place) {
      startPlacement(st, card, it);
      return;
    } else if (it.verb) {
      dispatchAction({ action: 'play', instance_id: card.id, verb: it.verb });
    }
    renderAll();
  }

  function beginPending(p) {
    // The viewer would cover the mat: hide it while choosing, restore it afterwards.
    if (S.viewer) { S.resumeViewer = S.viewer; S.viewer = null; }
    S.pending = p;
  }
  function endPending() {
    S.pending = null;
    if (S.resumeViewer) { S.viewer = S.resumeViewer; S.resumeViewer = null; }
  }

  // Re-validate a pending zone choice / target choice against a freshly rendered state.
  function refreshPending(st) {
    const p = S.pending;
    if (!p) return;
    const card = findCard(st, p.cardId);
    if (!card || card.zone !== p.zone || card.slot_index !== p.slot) { endPending(); return; }
    if (p.mode === 'place') {
      // Recompute from the new state: occupied zones drop out, freed zones come back.
      let free = [];
      p.zones.forEach(function (z) { free = free.concat(freeSlots(st, p.side, z)); });
      if (p.pendulum) free = free.filter(function (t) { return t.slot === 0 || t.slot === 4; });
      p.targets = free;
    } else {
      p.targets = p.targets.filter(function (id) {
        const c = findCard(st, id);
        return c && (c.zone === 'MMZ' || c.zone === 'EMZ');
      });
    }
    if (!p.targets.length && p.mode !== 'attack') {
      endPending();
      toast('No free zone left for that action.');
    }
  }

  function startPlacement(st, card, it) {
    const side = sideOf(card);
    let targets = [];
    it.place.forEach(function (zone) { targets = targets.concat(freeSlots(st, side, zone)); });
    if (it.pendulum) targets = targets.filter(function (t) { return t.slot === 0 || t.slot === 4; });
    if (!targets.length) {
      toast('No free zone for that action.');
      renderAll();
      return;
    }
    if (targets.length === 1) {
      const t = targets[0];
      dispatchAction({ action: 'play', instance_id: card.id, verb: it.verb, target_zone: t.zone, target_slot: t.slot, target_player: t.player });
      renderAll();
      return;
    }
    beginPending({ mode: 'place', cardId: card.id, verb: it.verb, targets: targets, zones: it.place, side: side, pendulum: !!it.pendulum,
      zone: card.zone, slot: card.slot_index,
      label: it.label + ': choose a zone for ' + (view(card).name || 'the card') });
    renderAll();
  }

  // ------------------------------------------------------------------
  // Pile viewer
  // ------------------------------------------------------------------
  function openViewer(player, zone) {
    S.viewer = { player: player, zone: zone, query: '' };
    if (zone === 'MAIN_DECK') dispatchAction({ action: 'mark_searched', player: player });
  }

  function renderViewer(st) {
    const vw = S.viewer;
    if (!vw || !st) return '';
    const board = st.players[vw.player];
    if (!board) return '';
    const cards = (board.piles && board.piles[vw.zone]) || [];
    const q = (vw.query || '').trim().toLowerCase();
    const filtered = cards.filter(function (c) {
      if (!q) return true;
      return ((view(c).name || '') + '').toLowerCase().indexOf(q) !== -1;
    });
    const switcher = ['MAIN_DECK', 'EXTRA_DECK', 'GY', 'BANISHED'].map(function (z) {
      const cnt = ((board.piles || {})[z] || []).length;
      return '<button type="button" class="oy-vp-btn' + (vw.zone === z ? ' primary' : '') + '" data-ui="viewer-zone" data-zone="' + z + '">' + escapeHtml(ZONE_NAMES[z]) + ' (' + cnt + ')</button>';
    }).join('');
    let tools = '';
    if (vw.zone === 'MAIN_DECK') {
      tools = '<button type="button" class="oy-vp-btn" data-act="shuffle" data-player="' + vw.player + '">Shuffle</button>' +
        '<button type="button" class="oy-vp-btn" data-act="excavate" data-player="' + vw.player + '" data-count="3">Excavate 3</button>';
    }
    let note = '';
    if (vw.zone === 'MAIN_DECK' && board.deck_searched) {
      note = '<div class="oy-vp-modal-note warn"><span>Deck viewed — shuffle it after searching.</span><button type="button" class="oy-vp-btn" data-act="shuffle" data-player="' + vw.player + '">Shuffle now</button></div>';
    }
    let excavated = '';
    if (vw.zone === 'MAIN_DECK' && st.excavated && st.excavated.player === vw.player && st.excavated.cards.length) {
      excavated = '<div class="oy-vp-modal-note info"><div>Excavated top ' + st.excavated.cards.length + ' — click a card for its actions</div>' +
        '<div class="oy-vp-modal-grid" style="margin-top:6px;">' + st.excavated.cards.map(function (c) {
          return '<div class="oy-vp-modal-tile">' + renderCard(c, { flat: true }) + '<div class="oy-vp-modal-tile-name">' + escapeHtml(view(c).name) + '</div></div>';
        }).join('') + '</div></div>';
    }
    const tiles = filtered.map(function (c) {
      const v = view(c);
      const showFace = !c.hidden || !!c.peek;
      const nm = showFace ? v.name + (c.face_down ? ' (face-down)' : '') : (c.accessible_label || 'Hidden card');
      const tileCard = showFace ? Object.assign({}, v, { hidden: false, face_down: false, is_def: false }) : c;
      return '<div class="oy-vp-modal-tile">' + renderCard(tileCard, { flat: true }) + '<div class="oy-vp-modal-tile-name" title="' + escapeHtml(nm) + '">' + escapeHtml(nm) + '</div></div>';
    }).join('') || '<div class="oy-vp-hint" style="padding:16px;">No cards here.</div>';
    const who = vw.player === st.bottom_player ? 'Your' : "Opponent's";
    return (
      '<div class="oy-vp-modal-backdrop" data-ui="close-viewer">' +
        '<div class="oy-vp-modal" role="dialog" aria-modal="true" aria-label="' + escapeHtml(who + ' ' + ZONE_NAMES[vw.zone]) + '">' +
          '<div class="oy-vp-modal-header">' +
            '<div class="oy-vp-modal-title">' + escapeHtml(vw.player.toUpperCase() + ' · ' + who + ' ' + ZONE_NAMES[vw.zone]) + ' (' + cards.length + ')</div>' +
            '<button type="button" class="oy-vp-btn" data-ui="close-viewer">Close (Esc)</button>' +
          '</div>' +
          '<div class="oy-vp-modal-body">' +
            '<div class="oy-vp-modal-controls">' + switcher + '</div>' +
            '<div class="oy-vp-modal-controls">' +
              '<input type="text" class="oy-vp-modal-search" id="oy-vp-modal-search-input" placeholder="Filter by name…" value="' + escapeHtml(vw.query || '') + '"/>' + tools +
            '</div>' +
            note + excavated +
            '<div class="oy-vp-modal-grid">' + tiles + '</div>' +
          '</div>' +
        '</div>' +
      '</div>'
    );
  }

  // ------------------------------------------------------------------
  // Render & fit
  // ------------------------------------------------------------------
  const LARGE_W = 1600;
  const LARGE_H = 760;
  function isLargeScreen() {
    return window.innerWidth >= LARGE_W && window.innerHeight >= LARGE_H;
  }

  function fitBoard() {
    const mount = document.getElementById('oy-playtest-board-mount');
    if (!mount) return;
    const table = mount.querySelector('.oy-vp-table');
    if (!table) return;
    const gap = 6;
    const large = isLargeScreen();
    // Large screens: the board fills the whole viewport height (the page scrolls past the
    // setup row when the layout switches into large mode, see the end of this function) and your hand gets bigger cards.
    const handScale = large ? 1.5 : 0.82;
    const rows = 5 + 0.62 + handScale;
    const shell = mount.querySelector('.oy-vp-shell');
    let pz = 1;
    if (large && shell) {
      const tracks = getComputedStyle(shell).gridTemplateColumns.split(' ').map(parseFloat);
      if (tracks.length === 3) pz = Math.max(1, Math.min(2.1, tracks[0] / 280, tracks[2] / 300));
    }
    mount.style.setProperty('--pz', pz.toFixed(3));
    mount.style.setProperty('--hand-scale', String(handScale));
    const availW = table.clientWidth - 16 - 6 * gap - 2;
    const cwW = availW / 7;
    const topOffset = Math.max(0, mount.getBoundingClientRect().top + window.scrollY);
    const viewportH = window.innerHeight;
    let availH = viewportH - (large ? 0 : Math.min(topOffset, 260)) - 18;
    if (availH < 420) availH = 420;
    // 5 mat rows + 0.62 (top hand) + handScale (bottom hand) card heights, plus padding and gaps
    const cwH = (availH - 4 * gap - 16 - 2 * 10 - 2 * 6 - 12) / (rows * 1.4576);
    const cw = Math.max(42, Math.min(large ? 220 : 118, Math.floor(Math.min(cwW, cwH))));
    mount.style.setProperty('--cw', cw + 'px');
    const boardH = Math.round(cw * 1.4576 * rows + 4 * gap + 16 + 20 + 12 + 12);
    mount.style.setProperty('--board-h', Math.max(boardH, 520) + 'px');
    // The board is sized to the full viewport on large screens: bring it into view on the
    // first large render and whenever the viewport size changes while large (maximising,
    // moving to another monitor). Ordinary re-renders keep the user's scroll position.
    const vpKey = window.innerWidth + 'x' + window.innerHeight;
    if (large && S.fitViewport !== vpKey) {
      mount.style.scrollMarginTop = '6px';
      mount.scrollIntoView({ block: 'start' });
    }
    S.fitViewport = vpKey;
  }

  function renderAll() {
    const mount = document.getElementById('oy-playtest-board-mount');
    const st = S.state;
    if (!mount || !st) return;
    const active = document.activeElement;
    const keepId = active && active.id && (active.id === 'oy-vp-modal-search-input' || active.id.indexOf('oy-vp-lp-input-') === 0) ? active.id : null;
    const caret = keepId && active.selectionStart !== undefined ? active.selectionStart : null;
    const logEl = document.getElementById('oy-vp-log-list');
    const logScroll = logEl ? logEl.scrollTop : 0;

    mount.innerHTML =
      '<div class="oy-vp-shell">' +
        renderPreview(st) +
        '<section class="oy-vp-table" aria-label="Duel mat">' +
          renderHand(st, st.top_player, 'top') +
          renderMat(st) +
          renderHand(st, st.bottom_player, 'bottom') +
          renderBanner() +
        '</section>' +
        renderSide(st) +
      '</div>' +
      renderViewer(st) +
      renderMenu(st) +
      renderConfirm();

    fitBoard();
    const newLog = document.getElementById('oy-vp-log-list');
    if (newLog) newLog.scrollTop = logScroll;
    if (keepId) {
      const el = document.getElementById(keepId);
      if (el) {
        el.focus();
        try { if (caret !== null && el.type === 'text') el.setSelectionRange(caret, caret); } catch (err) { /* number inputs */ }
      }
    }
  }

  function renderConfirm() {
    if (S.confirm !== 'reset') return '';
    return (
      '<div class="oy-vp-modal-backdrop">' +
        '<div class="oy-vp-confirm" role="alertdialog" aria-modal="true" aria-labelledby="oy-vp-confirm-title">' +
          '<div class="oy-vp-confirm-title" id="oy-vp-confirm-title">Reset the duel?</div>' +
          '<div class="oy-vp-confirm-text">Both players start over with shuffled Decks and fresh 5-card hands at 8000 LP. You can undo this.</div>' +
          '<div class="oy-vp-confirm-btns">' +
            '<button type="button" class="oy-vp-btn" data-act="cancel_confirm">Cancel</button>' +
            '<button type="button" class="oy-vp-btn danger" data-act="confirm_reset" id="oy-vp-confirm-ok">Reset duel</button>' +
          '</div>' +
        '</div>' +
      '</div>'
    );
  }

  function updatePreviewOnly() {
    const slot = document.getElementById('oy-vp-preview-slot');
    if (slot && S.state) slot.innerHTML = renderPreviewInner(S.state, previewCard(S.state));
  }

  function lpAmount(player) {
    const el = document.getElementById('oy-vp-lp-input-' + player);
    const raw = el ? el.value : S.lpInput[player];
    const n = parseInt(raw, 10);
    return isNaN(n) || n <= 0 ? 0 : n;
  }

  // ------------------------------------------------------------------
  // Events
  // ------------------------------------------------------------------
  function bindEventsOnce() {
    if (window.__oyVisualBoardBound) return;
    window.__oyVisualBoardBound = true;

    document.addEventListener('mouseover', function (e) {
      if (!S.state || !e.target || !e.target.closest) return;
      const el = e.target.closest('#oy-playtest-board-mount [data-card-id]');
      if (!el) return;
      const card = findCard(S.state, el.getAttribute('data-card-id'));
      if (card && (!S.hoverCard || S.hoverCard.id !== card.id)) {
        S.hoverCard = card;
        updatePreviewOnly();
      }
    });

    window.addEventListener('resize', function () { if (S.state) fitBoard(); });

    document.addEventListener('click', function (e) {
      const t = e.target;
      if (!t || !t.closest || !S.state) return;
      const mount = document.getElementById('oy-playtest-board-mount');
      if (!mount || !mount.contains(t)) {
        if (S.menu) { S.menu = null; renderAll(); }
        return;
      }
      const st = S.state;

      // Menu item
      const mi = t.closest('[data-menu-idx]');
      if (mi) {
        const it = (S.menuItems || [])[parseInt(mi.getAttribute('data-menu-idx'), 10)];
        runMenuItem(st, it);
        return;
      }
      if (S.menu && !t.closest('.oy-vp-menu')) {
        S.menu = null;
        // fall through so the click still acts on what was clicked
      }

      const ui = t.closest('[data-ui]');
      if (ui) {
        const u = ui.getAttribute('data-ui');
        if (u === 'close-viewer' && (ui === t || t.closest('button[data-ui="close-viewer"]'))) {
          S.viewer = null; renderAll(); return;
        }
        if (u === 'viewer-zone') {
          openViewer(S.viewer.player, ui.getAttribute('data-zone')); renderAll(); return;
        }
        if (u === 'cancel-pending') { endPending(); renderAll(); return; }
        if (u === 'direct-attack' && S.pending) {
          dispatchAction({ action: 'attack', instance_id: S.pending.cardId });
          endPending(); renderAll(); return;
        }
        if (u === 'detach') {
          dispatchAction({ action: 'detach_material', material_id: ui.getAttribute('data-mat-id'), target_zone: 'GY' }); return;
        }
        if (u === 'lp-minus' || u === 'lp-plus') {
          const pl = ui.getAttribute('data-player');
          const amt = lpAmount(pl);
          if (!amt) { toast('Enter an LP amount first.'); return; }
          dispatchAction({ action: 'adjust_lp', player: pl, delta: u === 'lp-minus' ? -amt : amt, mode: 'delta' });
          S.lpInput[pl] = '';
          return;
        }
      }

      // Generic action buttons
      const btn = t.closest('[data-act]');
      if (btn) {
        const act = btn.getAttribute('data-act');
        const pl = btn.getAttribute('data-player');
        if (act === 'draw') dispatchAction({ action: 'draw', player: pl, count: 1 });
        else if (act === 'shuffle') dispatchAction({ action: 'shuffle', player: pl });
        else if (act === 'new_hand') dispatchAction({ action: 'new_hand', player: pl, size: 5 });
        else if (act === 'excavate') dispatchAction({ action: 'excavate', player: pl, count: parseInt(btn.getAttribute('data-count') || '3', 10) });
        else if (act === 'spawn_token') dispatchAction({ action: 'spawn_token', player: pl });
        else if (act === 'lp_half') dispatchAction({ action: 'adjust_lp', player: pl, delta: 0, mode: 'halve' });
        else if (act === 'set_phase') dispatchAction({ action: 'set_phase', phase: btn.getAttribute('data-phase') });
        else if (act === 'reset_duel') { S.confirm = 'reset'; renderAll(); }
        else if (act === 'confirm_reset') { S.confirm = null; dispatchAction({ action: 'reset_duel' }); renderAll(); }
        else if (act === 'cancel_confirm') { S.confirm = null; renderAll(); }
        else dispatchAction({ action: act });
        return;
      }

      // Pending: zone placement
      if (S.pending && S.pending.mode === 'place') {
        const slotEl = t.closest('.oy-vp-slot.oy-vp-target');
        if (slotEl) {
          const slotStr = slotEl.getAttribute('data-drop-slot');
          const zone = slotEl.getAttribute('data-drop-zone');
          const slot = slotStr !== null ? parseInt(slotStr, 10) : null;
          const match = S.pending.targets.filter(function (tg) {
            return tg.zone === zone && tg.slot === slot && (zone === 'EMZ' || tg.player === slotEl.getAttribute('data-drop-player'));
          })[0];
          if (match) {
            dispatchAction({
              action: 'play', instance_id: S.pending.cardId, verb: S.pending.verb,
              target_zone: match.zone, target_player: match.player, target_slot: match.slot,
            });
          }
          endPending();
          renderAll();
          return;
        }
      }
      // Pending: attack / attach target
      if (S.pending && (S.pending.mode === 'attack' || S.pending.mode === 'attach')) {
        const tc = t.closest('.oy-vp-card.oy-vp-target-card[data-card-id]');
        if (tc) {
          const tid = tc.getAttribute('data-card-id');
          if (S.pending.mode === 'attack') dispatchAction({ action: 'attack', instance_id: S.pending.cardId, target_id: tid });
          else dispatchAction({ action: 'attach_material', source_id: S.pending.cardId, target_xyz_id: tid });
          endPending();
          renderAll();
          return;
        }
      }

      // Pile click: Deck opens its menu, other piles open the viewer
      const pile = t.closest('[data-pile-player][data-pile-zone]');
      if (pile) {
        const pl = pile.getAttribute('data-pile-player');
        const zn = pile.getAttribute('data-pile-zone');
        S.pending = null;
        if (zn === 'MAIN_DECK') {
          S.menu = { kind: 'pile', player: pl, zone: zn, x: e.clientX + 4, y: e.clientY + 4 };
        } else {
          openViewer(pl, zn);
        }
        renderAll();
        return;
      }

      // Card click: select, pin preview, open its action menu
      const cardEl = t.closest('.oy-vp-card[data-card-id], .oy-vp-pv-mat [data-card-id]');
      if (cardEl) {
        const cid = cardEl.getAttribute('data-card-id');
        S.pending = null;
        S.selectedId = cid;
        S.pinnedId = cid;
        const opened = findCard(st, cid);
        S.menu = { kind: 'card', cardId: cid, x: e.clientX + 6, y: e.clientY + 6,
          zone: opened ? opened.zone : null, slot: opened ? opened.slot_index : null };
        dispatchAction({ action: 'select_card', instance_id: cid });
        renderAll();
        return;
      }

      if (S.menu === null) renderAll();
    });

    document.addEventListener('keydown', function (e) {
      if (e.key === 'Enter' && e.target && e.target.classList && e.target.classList.contains('oy-vp-card')) {
        const r = e.target.getBoundingClientRect();
        e.target.dispatchEvent(new MouseEvent('click', { bubbles: true, clientX: r.left + r.width / 2, clientY: r.bottom }));
        return;
      }
      if (e.key === 'Enter' && e.target && e.target.id && e.target.id.indexOf('oy-vp-lp-input-') === 0) {
        const pl = e.target.id.slice('oy-vp-lp-input-'.length);
        const amt = lpAmount(pl);
        if (amt) dispatchAction({ action: 'adjust_lp', player: pl, delta: -amt, mode: 'delta' });
        S.lpInput[pl] = '';
        return;
      }
      if (e.key === 'Escape' && (S.menu || S.viewer || S.pending || S.confirm)) {
        if (S.confirm) S.confirm = null;
        else if (S.menu) S.menu = null;
        else if (S.pending) endPending();
        else S.viewer = null;
        renderAll();
      }
    });

    document.addEventListener('input', function (e) {
      const t = e.target;
      if (!t || !t.id) return;
      if (t.id === 'oy-vp-modal-search-input' && S.viewer) {
        S.viewer.query = t.value || '';
        renderAll();
      } else if (t.id.indexOf('oy-vp-lp-input-') === 0) {
        S.lpInput[t.id.slice('oy-vp-lp-input-'.length)] = t.value || '';
      }
    });

    // Drag and drop (optional shortcut; click menus remain the primary interaction)
    document.addEventListener('dragstart', function (e) {
      const el = e.target && e.target.closest ? e.target.closest('#oy-playtest-board-mount [data-card-id]') : null;
      if (!el) return;
      S.dragCardId = el.getAttribute('data-card-id');
      S.menu = null;
      if (e.dataTransfer) {
        e.dataTransfer.setData('text/plain', S.dragCardId);
        e.dataTransfer.effectAllowed = 'move';
      }
    });
    document.addEventListener('dragover', function (e) {
      if (!S.dragCardId) return;
      const el = e.target && e.target.closest ? e.target.closest('[data-drop-zone]') : null;
      if (!el) return;
      e.preventDefault();
      if (e.dataTransfer) e.dataTransfer.dropEffect = 'move';
      el.classList.add('drag-over');
    });
    document.addEventListener('dragleave', function (e) {
      const el = e.target && e.target.closest ? e.target.closest('[data-drop-zone]') : null;
      if (el) el.classList.remove('drag-over');
    });
    document.addEventListener('drop', function (e) {
      const el = e.target && e.target.closest ? e.target.closest('[data-drop-zone]') : null;
      if (!el || !S.dragCardId) return;
      e.preventDefault();
      el.classList.remove('drag-over');
      const cid = S.dragCardId;
      S.dragCardId = null;
      const slotStr = el.getAttribute('data-drop-slot');
      S.viewer = null;
      dispatchAction({
        action: 'move', instance_id: cid,
        target_player: el.getAttribute('data-drop-player'),
        target_zone: el.getAttribute('data-drop-zone'),
        target_slot: slotStr !== null ? parseInt(slotStr, 10) : null,
      });
    });
    document.addEventListener('dragend', function () {
      S.dragCardId = null;
      document.querySelectorAll('.drag-over').forEach(function (el) { el.classList.remove('drag-over'); });
    });
  }

  window.OpenYuGiPlaytest = {
    render: function (next) {
      bindEventsOnce();
      if (next && next.players) {
        ['p1', 'p2'].forEach(function (pid) {
          const prev = S.prevLp[pid];
          const cur = next.players[pid] ? next.players[pid].lp : null;
          if (prev !== null && cur !== null && cur !== prev) S.lpDelta[pid] = { val: cur - prev, ts: Date.now() };
          S.prevLp[pid] = cur;
        });
      }
      S.state = next;
      // Drop UI references to cards that no longer exist / moved
      refreshPending(next);
      if (S.menu && S.menu.kind === 'card') {
        const mc = findCard(next, S.menu.cardId);
        // Close a menu whose card is gone or moved: it would be anchored over another card.
        if (!mc || mc.zone !== S.menu.zone || mc.slot_index !== S.menu.slot) S.menu = null;
      }
      if (S.selectedId && !findCard(next, S.selectedId)) S.selectedId = null;
      renderAll();
    },
    onImgError: function (img) {
      const fb = img.getAttribute('data-fb');
      if (fb && img.getAttribute('data-tried-fb') !== '1') {
        img.setAttribute('data-tried-fb', '1');
        img.src = fb;
        return;
      }
      img.style.display = 'none';
      const fallback = img.nextElementSibling;
      if (fallback) fallback.style.display = 'block';
    },
    escapeHtml: escapeHtml,
    _store: S,
  };
})();
</script>
"""
