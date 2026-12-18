"""Self-contained CSS, inline SVG card back, and interactive HTML5/JS tabletop renderer
for the YGOPro / Master Duel-style Visual Playtest Board (/playtest).

Works 100% offline and inside PyInstaller bundles with zero Node/npm build step.
"""

from __future__ import annotations

PLAYTEST_BOARD_CSS = """
<style id="oy-visual-playtest-css">
/* ==========================================================================
   OpenYuGi Visual Tabletop Playtest Board (Master Rule 5)
   ========================================================================== */
.oy-vp-shell {
  display: grid;
  grid-template-columns: minmax(0, 1fr) 316px;
  gap: 12px;
  width: 100%;
  min-width: 0;
  align-items: start;
  position: relative;
}
.oy-vp-shell.inspector-collapsed {
  grid-template-columns: minmax(0, 1fr);
}
@media (max-width: 1220px) {
  .oy-vp-shell {
    grid-template-columns: minmax(0, 1fr);
  }
}

/* ---------- Tabletop Playmat Canvas ---------- */
.oy-vp-playmat {
  position: relative;
  border-radius: 18px;
  padding: 12px 14px 10px;
  background:
    radial-gradient(ellipse 75% 42% at 50% 8%, rgba(244, 63, 94, 0.13), transparent 65%),
    radial-gradient(ellipse 75% 42% at 50% 92%, rgba(56, 189, 248, 0.14), transparent 65%),
    radial-gradient(circle at 50% 50%, rgba(139, 92, 246, 0.10), transparent 52%),
    repeating-linear-gradient(
      0deg,
      rgba(255, 255, 255, 0.018) 0px,
      rgba(255, 255, 255, 0.018) 1px,
      transparent 1px,
      transparent 34px
    ),
    repeating-linear-gradient(
      90deg,
      rgba(255, 255, 255, 0.018) 0px,
      rgba(255, 255, 255, 0.018) 1px,
      transparent 1px,
      transparent 34px
    ),
    linear-gradient(180deg, #0f1324 0%, #0b0e1c 50%, #0e1426 100%);
  border: 1px solid rgba(255, 255, 255, 0.12);
  box-shadow:
    inset 0 0 60px rgba(0, 0, 0, 0.55),
    0 18px 44px rgba(0, 0, 0, 0.45);
  display: flex;
  flex-direction: column;
  gap: 8px;
  min-width: 0;
  overflow: visible;
  user-select: none;
}

/* ---------- Fanned Hands ---------- */
.oy-vp-hand-tray {
  position: relative;
  border-radius: 12px;
  padding: 6px 10px 8px;
  background: rgba(8, 11, 22, 0.58);
  border: 1px solid rgba(255, 255, 255, 0.08);
  display: flex;
  flex-direction: column;
  gap: 4px;
  transition: border-color 0.15s, background 0.15s, box-shadow 0.15s;
}
.oy-vp-hand-tray.p1-side {
  border-color: rgba(56, 189, 248, 0.28);
  background: linear-gradient(180deg, rgba(14, 24, 42, 0.52), rgba(8, 13, 26, 0.72));
}
.oy-vp-hand-tray.p2-side {
  border-color: rgba(244, 63, 94, 0.28);
  background: linear-gradient(180deg, rgba(32, 13, 24, 0.62), rgba(16, 10, 22, 0.52));
}
.oy-vp-hand-tray.drag-over {
  border-color: #6fcf7c !important;
  box-shadow: inset 0 0 0 2px rgba(111, 207, 124, 0.55), 0 0 18px rgba(111, 207, 124, 0.28);
  background: rgba(111, 207, 124, 0.10) !important;
}
.oy-vp-hand-header {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 8px;
  flex-wrap: wrap;
}
.oy-vp-hand-title {
  font-size: 11px;
  font-weight: 700;
  letter-spacing: 0.4px;
  color: #cbd5e1;
  display: flex;
  align-items: center;
  gap: 6px;
}
.oy-vp-hand-pill {
  font-family: var(--oy-font-mono);
  font-size: 10px;
  font-weight: 800;
  padding: 1px 7px;
  border-radius: 999px;
  background: rgba(255, 255, 255, 0.10);
  color: #f8fafc;
}
.oy-vp-hand-actions {
  display: flex;
  align-items: center;
  gap: 5px;
}
.oy-vp-mini-btn {
  appearance: none;
  border: 1px solid rgba(255, 255, 255, 0.18);
  background: rgba(255, 255, 255, 0.07);
  color: #f1f5f9;
  font-size: 10.5px;
  font-weight: 700;
  padding: 3px 9px;
  border-radius: 999px;
  cursor: pointer;
  transition: background 0.14s, border-color 0.14s, transform 0.12s;
  line-height: 1.2;
}
.oy-vp-mini-btn:hover:not(:disabled) {
  background: rgba(203, 166, 247, 0.22);
  border-color: rgba(203, 166, 247, 0.65);
  transform: translateY(-1px);
}
.oy-vp-mini-btn:disabled {
  opacity: 0.38;
  cursor: not-allowed;
}
.oy-vp-mini-btn.accent {
  background: linear-gradient(135deg, #38bdf8, #818cf8);
  border-color: rgba(125, 211, 252, 0.8);
  color: #090d1a;
}
.oy-vp-mini-btn.accent:hover:not(:disabled) {
  filter: brightness(1.08);
}
.oy-vp-mini-btn.danger {
  background: rgba(244, 63, 94, 0.18);
  border-color: rgba(244, 63, 94, 0.55);
  color: #fecdd3;
}
.oy-vp-mini-btn.gold {
  background: rgba(245, 158, 11, 0.18);
  border-color: rgba(245, 158, 11, 0.55);
  color: #fde68a;
}

.oy-vp-hand-fan {
  display: flex;
  align-items: flex-end;
  justify-content: center;
  min-height: 98px;
  padding: 8px 18px 4px;
  overflow-x: auto;
  overflow-y: visible;
  scrollbar-width: thin;
}
.oy-vp-hand-tray.p2-side .oy-vp-hand-fan {
  min-height: 82px;
  align-items: flex-start;
  padding: 4px 18px 8px;
}
.oy-vp-hand-empty {
  font-size: 11px;
  color: #64748b;
  font-style: italic;
  align-self: center;
}
.oy-vp-hand-slot {
  position: relative;
  flex: 0 0 68px;
  width: 68px;
  height: 98px;
  margin-left: var(--fan-overlap, -12px);
  transform: translateY(var(--fan-y, 0px)) rotate(var(--fan-rot, 0deg));
  transform-origin: bottom center;
  transition: transform 0.18s cubic-bezier(0.22, 1, 0.36, 1), z-index 0s, filter 0.18s;
  z-index: var(--fan-z, 1);
}
.oy-vp-hand-tray.p2-side .oy-vp-hand-slot {
  flex: 0 0 56px;
  width: 56px;
  height: 81px;
  transform-origin: top center;
}
.oy-vp-hand-slot:first-child {
  margin-left: 0;
}
.oy-vp-hand-slot:hover {
  transform: translateY(-20px) scale(1.22) rotate(0deg) !important;
  z-index: 60 !important;
  filter: drop-shadow(0 12px 18px rgba(0, 0, 0, 0.65));
}
.oy-vp-hand-tray.p2-side .oy-vp-hand-slot:hover {
  transform: translateY(14px) scale(1.22) rotate(0deg) !important;
}

/* ---------- 7-Column Master Rule 5 Grid ---------- */
.oy-vp-grid-wrap {
  width: 100%;
  overflow-x: auto;
  padding: 2px 0;
}
.oy-vp-grid {
  display: flex;
  flex-direction: column;
  gap: 7px;
  min-width: 670px;
}
.oy-vp-row {
  display: grid;
  grid-template-columns: repeat(7, minmax(0, 1fr));
  gap: 8px;
  align-items: center;
}

/* ---------- Zone Slots ---------- */
.oy-vp-slot {
  position: relative;
  width: 100%;
  height: 104px;
  border-radius: 10px;
  border: 1.5px solid rgba(255, 255, 255, 0.12);
  background: rgba(10, 14, 28, 0.56);
  display: flex;
  align-items: center;
  justify-content: center;
  transition: border-color 0.15s, background 0.15s, box-shadow 0.15s;
}
.oy-vp-slot.p1-zone {
  border-color: rgba(56, 189, 248, 0.28);
  box-shadow: inset 0 0 14px rgba(56, 189, 248, 0.06);
}
.oy-vp-slot.p2-zone {
  border-color: rgba(244, 63, 94, 0.28);
  box-shadow: inset 0 0 14px rgba(244, 63, 94, 0.06);
}
.oy-vp-slot.field-zone {
  border-color: rgba(52, 211, 153, 0.36);
  background: rgba(16, 185, 129, 0.06);
}
.oy-vp-slot.emz-zone {
  border-color: rgba(168, 85, 247, 0.62);
  background: radial-gradient(circle at 50% 50%, rgba(168, 85, 247, 0.20), rgba(15, 12, 32, 0.72));
  box-shadow:
    inset 0 0 18px rgba(168, 85, 247, 0.18),
    0 0 14px rgba(168, 85, 247, 0.16);
}
.oy-vp-slot.drop-ready {
  border-style: dashed;
  border-color: rgba(111, 207, 124, 0.75);
  background: rgba(111, 207, 124, 0.09);
  cursor: pointer;
}
.oy-vp-slot.drag-over {
  border: 2px solid #6fcf7c !important;
  background: rgba(111, 207, 124, 0.20) !important;
  box-shadow: 0 0 18px rgba(111, 207, 124, 0.45) !important;
}
.oy-vp-slot-watermark {
  position: absolute;
  inset: 0;
  display: flex;
  flex-direction: column;
  align-items: center;
  justify-content: center;
  pointer-events: none;
  gap: 2px;
}
.oy-vp-slot-code {
  font-family: var(--oy-font-mono);
  font-size: 9.5px;
  font-weight: 800;
  letter-spacing: 0.08em;
  text-transform: uppercase;
  color: rgba(148, 163, 184, 0.45);
}
.oy-vp-slot.p1-zone .oy-vp-slot-code { color: rgba(125, 211, 252, 0.42); }
.oy-vp-slot.p2-zone .oy-vp-slot-code { color: rgba(253, 164, 175, 0.42); }
.oy-vp-slot.emz-zone .oy-vp-slot-code { color: rgba(216, 180, 254, 0.82); }
.oy-vp-pend-tag {
  position: absolute;
  top: -7px;
  z-index: 4;
  pointer-events: none;
  font-family: var(--oy-font-mono);
  font-size: 9px;
  font-weight: 800;
  padding: 0 5px;
  border-radius: 4px;
  background: #0f172a;
  color: #38bdf8;
  border: 1px solid rgba(56, 189, 248, 0.6);
}
.oy-vp-pend-tag.left { left: 4px; }
.oy-vp-pend-tag.right { right: 4px; color: #f472b6; border-color: rgba(244, 114, 182, 0.6); }

/* ---------- Stacked Pile Zones (Deck / Extra / GY / Banished) ---------- */
.oy-vp-pile-pair {
  display: grid;
  grid-template-rows: 1fr 1fr;
  gap: 6px;
  height: 104px;
}
.oy-vp-pile {
  position: relative;
  width: 100%;
  height: 100%;
  border-radius: 10px;
  border: 1.5px solid rgba(255, 255, 255, 0.16);
  background: rgba(12, 16, 30, 0.72);
  display: flex;
  align-items: center;
  justify-content: center;
  cursor: pointer;
  overflow: visible;
  transition: transform 0.14s, border-color 0.14s, box-shadow 0.14s;
  padding: 4px;
}
.oy-vp-pile:hover {
  border-color: rgba(203, 166, 247, 0.75);
  transform: translateY(-1px);
  box-shadow: 0 6px 16px rgba(0, 0, 0, 0.45);
}
.oy-vp-pile.drag-over {
  border: 2px solid #6fcf7c !important;
  box-shadow: 0 0 18px rgba(111, 207, 124, 0.45) !important;
  background: rgba(111, 207, 124, 0.18) !important;
}
.oy-vp-pile.deck-out {
  border-style: dashed;
  border-color: #f43f5e;
  background: rgba(244, 63, 94, 0.14);
}
.oy-vp-pile-card-wrap {
  position: relative;
  width: 58px;
  height: 84px;
  border-radius: 5px;
  overflow: hidden;
  box-shadow: var(--pile-depth, 0 2px 6px rgba(0,0,0,0.5));
}
.oy-vp-pile.compact {
  height: 49px;
  justify-content: space-between;
  padding: 4px 7px;
  gap: 6px;
}
.oy-vp-pile.compact .oy-vp-pile-thumb {
  width: 28px;
  height: 40px;
  border-radius: 4px;
  overflow: hidden;
  flex-shrink: 0;
  border: 1px solid rgba(255,255,255,0.22);
  background: rgba(255,255,255,0.05);
}
.oy-vp-pile-meta {
  display: flex;
  flex-direction: column;
  align-items: flex-start;
  min-width: 0;
  flex: 1;
}
.oy-vp-pile-label {
  font-family: var(--oy-font-mono);
  font-size: 9px;
  font-weight: 800;
  letter-spacing: 0.05em;
  text-transform: uppercase;
  color: #94a3b8;
  line-height: 1.1;
}
.oy-vp-pile-count {
  position: absolute;
  bottom: 4px;
  right: 4px;
  z-index: 5;
  font-family: var(--oy-font-mono);
  font-size: 11px;
  font-weight: 900;
  padding: 1px 6px;
  border-radius: 999px;
  background: rgba(9, 12, 24, 0.90);
  color: #f8fafc;
  border: 1px solid rgba(255, 255, 255, 0.30);
  box-shadow: 0 2px 6px rgba(0, 0, 0, 0.6);
}
.oy-vp-pile.compact .oy-vp-pile-count {
  position: static;
  font-size: 11px;
  padding: 1px 6px;
}
.oy-vp-pile-badge-top {
  position: absolute;
  top: 3px;
  left: 4px;
  z-index: 5;
  font-family: var(--oy-font-mono);
  font-size: 8.5px;
  font-weight: 800;
  letter-spacing: 0.04em;
  padding: 1px 5px;
  border-radius: 4px;
  background: rgba(9, 12, 24, 0.85);
  color: #e2e8f0;
  border: 1px solid rgba(255, 255, 255, 0.16);
}

/* ---------- Center Bridge: EMZ + LP Bars + Phase Stepper ---------- */
.oy-vp-center-bridge {
  display: grid;
  grid-template-columns: minmax(0, 1fr) 92px minmax(0, 1.35fr) 92px minmax(0, 1fr);
  gap: 8px;
  align-items: center;
  padding: 4px 0;
  position: relative;
}
.oy-vp-lp-panel {
  position: relative;
  border-radius: 12px;
  padding: 6px 9px;
  background: rgba(10, 14, 28, 0.82);
  border: 1px solid rgba(255, 255, 255, 0.12);
  display: flex;
  flex-direction: column;
  gap: 4px;
  min-width: 0;
}
.oy-vp-lp-panel.p1 {
  border-color: rgba(56, 189, 248, 0.38);
}
.oy-vp-lp-panel.p2 {
  border-color: rgba(244, 63, 94, 0.38);
}
.oy-vp-lp-panel.active-turn {
  box-shadow: 0 0 0 1.5px #fbbf24, 0 0 16px rgba(251, 191, 36, 0.22);
}
.oy-vp-lp-top {
  display: flex;
  align-items: baseline;
  justify-content: space-between;
  gap: 6px;
}
.oy-vp-lp-name {
  font-size: 10.5px;
  font-weight: 800;
  letter-spacing: 0.3px;
  color: #cbd5e1;
  white-space: nowrap;
  overflow: hidden;
  text-overflow: ellipsis;
}
.oy-vp-lp-value {
  font-family: var(--oy-font-mono);
  font-size: 19px;
  font-weight: 900;
  line-height: 1;
  color: #ffffff;
  text-shadow: 0 0 12px rgba(255, 255, 255, 0.22);
}
.oy-vp-lp-bar-track {
  width: 100%;
  height: 6px;
  border-radius: 999px;
  background: rgba(255, 255, 255, 0.08);
  overflow: hidden;
}
.oy-vp-lp-bar-fill {
  height: 100%;
  border-radius: 999px;
  transition: width 0.35s cubic-bezier(0.22, 1, 0.36, 1);
}
.oy-vp-lp-panel.p1 .oy-vp-lp-bar-fill {
  background: linear-gradient(90deg, #0284c7, #38bdf8, #fbbf24);
}
.oy-vp-lp-panel.p2 .oy-vp-lp-bar-fill {
  background: linear-gradient(90deg, #be123c, #f43f5e, #fb923c);
}
.oy-vp-lp-btns {
  display: flex;
  flex-wrap: wrap;
  gap: 3px;
}
.oy-vp-lp-btn {
  appearance: none;
  border: 1px solid rgba(255, 255, 255, 0.14);
  background: rgba(255, 255, 255, 0.06);
  color: #e2e8f0;
  font-family: var(--oy-font-mono);
  font-size: 9.5px;
  font-weight: 800;
  padding: 2px 5px;
  border-radius: 5px;
  cursor: pointer;
  transition: background 0.12s, transform 0.1s;
}
.oy-vp-lp-btn:hover { background: rgba(255, 255, 255, 0.16); transform: translateY(-1px); }
.oy-vp-lp-btn.neg { color: #fda4af; border-color: rgba(244, 63, 94, 0.32); }
.oy-vp-lp-btn.pos { color: #86efac; border-color: rgba(34, 197, 94, 0.32); }
.oy-vp-lp-btn.half { color: #fde68a; border-color: rgba(245, 158, 11, 0.38); }

.oy-vp-lp-delta {
  position: absolute;
  top: -10px;
  right: 10px;
  font-family: var(--oy-font-mono);
  font-size: 13px;
  font-weight: 900;
  padding: 2px 7px;
  border-radius: 999px;
  pointer-events: none;
  animation: oyLpFloat 1.15s ease-out forwards;
  z-index: 30;
}
.oy-vp-lp-delta.neg { background: rgba(244, 63, 94, 0.92); color: #fff; }
.oy-vp-lp-delta.pos { background: rgba(34, 197, 94, 0.92); color: #052e16; }
@keyframes oyLpFloat {
  0% { opacity: 1; transform: translateY(0) scale(1.05); }
  100% { opacity: 0; transform: translateY(-22px) scale(0.95); }
}

.oy-vp-phase-hub {
  border-radius: 12px;
  padding: 7px 8px;
  background: linear-gradient(180deg, rgba(24, 20, 44, 0.92), rgba(13, 14, 28, 0.94));
  border: 1px solid rgba(168, 85, 247, 0.42);
  box-shadow: 0 4px 18px rgba(0, 0, 0, 0.35);
  display: flex;
  flex-direction: column;
  align-items: center;
  gap: 5px;
}
.oy-vp-turn-banner {
  display: flex;
  align-items: center;
  justify-content: center;
  gap: 6px;
  width: 100%;
}
.oy-vp-turn-pill {
  font-family: var(--oy-font-mono);
  font-size: 11px;
  font-weight: 900;
  padding: 2px 9px;
  border-radius: 999px;
  background: rgba(168, 85, 247, 0.24);
  color: #e9d5ff;
  border: 1px solid rgba(192, 132, 252, 0.55);
}
.oy-vp-phase-strip {
  display: flex;
  align-items: center;
  justify-content: center;
  gap: 3px;
  flex-wrap: wrap;
}
.oy-vp-phase-btn {
  appearance: none;
  border: 1px solid rgba(255, 255, 255, 0.14);
  background: rgba(255, 255, 255, 0.05);
  color: #94a3b8;
  font-family: var(--oy-font-mono);
  font-size: 10px;
  font-weight: 800;
  padding: 3px 6px;
  border-radius: 6px;
  cursor: pointer;
  transition: all 0.14s;
}
.oy-vp-phase-btn:hover {
  color: #fff;
  border-color: rgba(203, 166, 247, 0.55);
}
.oy-vp-phase-btn.active {
  background: linear-gradient(135deg, #c084fc, #818cf8);
  color: #0b0917;
  border-color: #e9d5ff;
  box-shadow: 0 0 12px rgba(192, 132, 252, 0.45);
}
.oy-vp-endturn-btn {
  appearance: none;
  border: 1px solid rgba(251, 191, 36, 0.65);
  background: linear-gradient(135deg, rgba(251, 191, 36, 0.24), rgba(245, 158, 11, 0.14));
  color: #fef08a;
  font-size: 10.5px;
  font-weight: 800;
  padding: 2px 10px;
  border-radius: 999px;
  cursor: pointer;
  transition: all 0.14s;
}
.oy-vp-endturn-btn:hover {
  background: linear-gradient(135deg, #fbbf24, #f59e0b);
  color: #1c1004;
}

/* ---------- Visual Card Component (59:86 ratio) ---------- */
.oy-vp-card {
  position: relative;
  width: 66px;
  height: 96px;
  border-radius: 6px;
  border: 1.5px solid rgba(255, 255, 255, 0.26);
  background: #1a1729;
  overflow: hidden;
  cursor: grab;
  transition: transform 0.2s cubic-bezier(0.22, 1, 0.36, 1), box-shadow 0.16s, border-color 0.16s;
  box-shadow: 0 4px 10px rgba(0, 0, 0, 0.55);
  display: block;
  padding: 0;
  text-align: left;
}
.oy-vp-hand-slot .oy-vp-card {
  width: 100%;
  height: 100%;
}
.oy-vp-card:active { cursor: grabbing; }
.oy-vp-card:hover {
  border-color: #e9d5ff;
  box-shadow: 0 0 0 1.5px rgba(203, 166, 247, 0.7), 0 8px 18px rgba(0, 0, 0, 0.65);
}
.oy-vp-card.selected {
  border-color: #fbbf24 !important;
  box-shadow: 0 0 0 2.5px #fbbf24, 0 0 20px rgba(251, 191, 36, 0.45) !important;
}
.oy-vp-card.is-def {
  transform: rotate(-90deg) scale(0.92);
}
.oy-vp-card.is-def:hover {
  transform: rotate(-90deg) scale(0.96);
}
.oy-vp-card.has-xyz {
  overflow: visible;
  box-shadow:
    -3px 3px 0 0 #312e81,
    -6px 6px 0 0 rgba(192, 132, 252, 0.65),
    0 6px 14px rgba(0, 0, 0, 0.65);
}
.oy-vp-card-inner {
  position: relative;
  width: 100%;
  height: 100%;
  border-radius: 5px;
  overflow: hidden;
}
.oy-vp-card-art {
  width: 100%;
  height: 100%;
  object-fit: cover;
  display: block;
  pointer-events: none;
}

/* Rich procedural Yu-Gi-Oh! card frame fallback (when local image is absent) */
.oy-vp-card-frame {
  width: 100%;
  height: 100%;
  padding: 3px;
  display: flex;
  flex-direction: column;
  justify-content: space-between;
  background: linear-gradient(160deg, var(--f-top, #c97d42), var(--f-bot, #7a421d));
  color: var(--f-ink, #fff7ed);
  font-family: var(--oy-font-body);
}
.oy-vp-card-frame.frame-normal  { --f-top: #dfc184; --f-bot: #9d7a3c; --f-ink: #1e1508; }
.oy-vp-card-frame.frame-effect  { --f-top: #d98245; --f-bot: #8a4319; --f-ink: #fff7ed; }
.oy-vp-card-frame.frame-ritual  { --f-top: #6090d8; --f-bot: #294c8a; --f-ink: #eff6ff; }
.oy-vp-card-frame.frame-fusion  { --f-top: #9d5cc4; --f-bot: #532675; --f-ink: #faf5ff; }
.oy-vp-card-frame.frame-synchro { --f-top: #eceef5; --f-bot: #a6aec2; --f-ink: #0f172a; }
.oy-vp-card-frame.frame-xyz     { --f-top: #262938; --f-bot: #0b0d14; --f-ink: #fef3c7; border: 1px solid rgba(251, 191, 36, 0.55); }
.oy-vp-card-frame.frame-link    { --f-top: #2563eb; --f-bot: #102a6b; --f-ink: #eff6ff; }
.oy-vp-card-frame.frame-spell   { --f-top: #1d9b7e; --f-bot: #0f5646; --f-ink: #ecfdf5; }
.oy-vp-card-frame.frame-trap    { --f-top: #bc3a82; --f-bot: #6a1947; --f-ink: #fdf2f8; }
.oy-vp-card-frame.frame-token   { --f-top: #64748b; --f-bot: #334155; --f-ink: #f8fafc; }

.oy-vp-frame-title {
  font-size: 7.5px;
  font-weight: 800;
  line-height: 1.15;
  padding: 1.5px 3px;
  border-radius: 2px;
  background: rgba(0, 0, 0, 0.24);
  color: inherit;
  white-space: nowrap;
  overflow: hidden;
  text-overflow: ellipsis;
}
.oy-vp-frame-artbox {
  flex: 1;
  margin: 2px 1px;
  border-radius: 2px;
  border: 1px solid rgba(255, 255, 255, 0.25);
  background:
    radial-gradient(circle at 50% 42%, rgba(255, 255, 255, 0.22), transparent 64%),
    linear-gradient(145deg, rgba(15, 23, 42, 0.65), rgba(2, 6, 23, 0.85));
  display: flex;
  flex-direction: column;
  align-items: center;
  justify-content: center;
  padding: 2px;
  text-align: center;
}
.oy-vp-frame-glyph {
  font-size: 13px;
  line-height: 1;
  opacity: 0.9;
}
.oy-vp-frame-sub {
  font-size: 6.5px;
  font-weight: 700;
  text-transform: uppercase;
  letter-spacing: 0.04em;
  color: rgba(255, 255, 255, 0.82);
  margin-top: 2px;
  max-width: 100%;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}
.oy-vp-frame-stats {
  font-family: var(--oy-font-mono);
  font-size: 7px;
  font-weight: 900;
  padding: 1px 3px;
  border-radius: 2px;
  background: rgba(0, 0, 0, 0.34);
  color: #f8fafc;
  display: flex;
  justify-content: space-between;
}

/* Overlay badges on cards */
.oy-vp-badge-stack {
  position: absolute;
  top: 2px;
  right: 2px;
  display: flex;
  flex-direction: column;
  gap: 2px;
  z-index: 4;
  pointer-events: none;
}
.oy-vp-badge {
  font-family: var(--oy-font-mono);
  font-size: 8.5px;
  font-weight: 900;
  padding: 1px 4px;
  border-radius: 4px;
  line-height: 1.1;
  box-shadow: 0 2px 5px rgba(0, 0, 0, 0.7);
}
.oy-vp-badge.xyz { background: #312e81; color: #fde047; border: 1px solid #facc15; }
.oy-vp-badge.ctr { background: #78350f; color: #fef08a; border: 1px solid #fbbf24; }
.oy-vp-badge.tok { background: #1e293b; color: #86efac; border: 1px solid #4ade80; }
.oy-vp-badge.pos { background: rgba(15, 23, 42, 0.88); color: #93c5fd; border: 1px solid rgba(147, 197, 253, 0.6); }

.oy-vp-atk-bar {
  position: absolute;
  left: 0;
  right: 0;
  bottom: 0;
  padding: 1.5px 3px;
  background: linear-gradient(180deg, transparent, rgba(5, 8, 18, 0.92) 32%);
  font-family: var(--oy-font-mono);
  font-size: 8px;
  font-weight: 900;
  color: #f8fafc;
  text-align: center;
  pointer-events: none;
  letter-spacing: -0.2px;
}

/* ---------- Floating Contextual Card Action Bar ---------- */
.oy-vp-action-bar {
  position: fixed;
  z-index: 1200;
  max-width: min(94vw, 560px);
  padding: 7px 10px;
  border-radius: 14px;
  background: rgba(13, 15, 30, 0.95);
  border: 1px solid rgba(203, 166, 247, 0.55);
  box-shadow: 0 14px 36px rgba(0, 0, 0, 0.72), 0 0 0 1px rgba(255, 255, 255, 0.08);
  backdrop-filter: blur(12px);
  display: flex;
  flex-direction: column;
  gap: 6px;
}
.oy-vp-action-bar-head {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 10px;
}
.oy-vp-action-bar-title {
  font-size: 11.5px;
  font-weight: 800;
  color: #f8fafc;
  white-space: nowrap;
  overflow: hidden;
  text-overflow: ellipsis;
}
.oy-vp-action-pills {
  display: flex;
  flex-wrap: wrap;
  gap: 4px;
}
.oy-vp-pill-btn {
  appearance: none;
  border: 1px solid rgba(255, 255, 255, 0.16);
  background: rgba(255, 255, 255, 0.07);
  color: #f1f5f9;
  font-size: 10.5px;
  font-weight: 700;
  padding: 4px 8px;
  border-radius: 8px;
  cursor: pointer;
  transition: background 0.12s, border-color 0.12s;
}
.oy-vp-pill-btn:hover {
  background: rgba(203, 166, 247, 0.24);
  border-color: rgba(203, 166, 247, 0.75);
}
.oy-vp-pill-btn.primary { background: rgba(56, 189, 248, 0.22); border-color: rgba(56, 189, 248, 0.65); color: #e0f2fe; }
.oy-vp-pill-btn.warn { background: rgba(245, 158, 11, 0.22); border-color: rgba(245, 158, 11, 0.65); color: #fef3c7; }
.oy-vp-pill-btn.danger { background: rgba(244, 63, 94, 0.22); border-color: rgba(244, 63, 94, 0.65); color: #ffe4e6; }

/* ---------- Right Side Card Zoom Inspector & Tools ---------- */
.oy-vp-inspector {
  border-radius: 16px;
  background: linear-gradient(180deg, rgba(17, 19, 34, 0.94), rgba(11, 13, 24, 0.96));
  border: 1px solid rgba(255, 255, 255, 0.12);
  padding: 10px;
  display: flex;
  flex-direction: column;
  gap: 10px;
  position: sticky;
  top: 12px;
}
.oy-vp-zoom-card {
  display: flex;
  flex-direction: column;
  gap: 8px;
  padding: 8px;
  border-radius: 12px;
  background: rgba(8, 10, 20, 0.68);
  border: 1px solid rgba(255, 255, 255, 0.08);
}
.oy-vp-zoom-art-wrap {
  width: 100%;
  max-width: 190px;
  aspect-ratio: 59 / 86;
  margin: 0 auto;
  border-radius: 8px;
  overflow: hidden;
  border: 1.5px solid rgba(255, 255, 255, 0.20);
  box-shadow: 0 12px 28px rgba(0, 0, 0, 0.62);
}
.oy-vp-zoom-art-wrap .oy-vp-card-frame { padding: 8px; }
.oy-vp-zoom-art-wrap .oy-vp-frame-title { font-size: 11px; padding: 3px 6px; }
.oy-vp-zoom-art-wrap .oy-vp-frame-glyph { font-size: 32px; }
.oy-vp-zoom-art-wrap .oy-vp-frame-sub { font-size: 10px; }
.oy-vp-zoom-art-wrap .oy-vp-frame-stats { font-size: 11px; padding: 3px 6px; }

.oy-vp-zoom-name {
  font-size: 13.5px;
  font-weight: 800;
  color: #f8fafc;
  line-height: 1.2;
}
.oy-vp-zoom-meta {
  display: flex;
  flex-wrap: wrap;
  gap: 4px;
}
.oy-vp-zoom-chip {
  font-family: var(--oy-font-mono);
  font-size: 10px;
  font-weight: 700;
  padding: 1.5px 6px;
  border-radius: 5px;
  background: rgba(255, 255, 255, 0.08);
  color: #cbd5e1;
}
.oy-vp-zoom-stats {
  font-family: var(--oy-font-mono);
  font-size: 11.5px;
  font-weight: 800;
  color: #fde68a;
}
.oy-vp-zoom-desc {
  font-size: 11.5px;
  line-height: 1.45;
  color: #cbd5e1;
  max-height: 120px;
  overflow-y: auto;
  padding-right: 4px;
  white-space: pre-wrap;
}

.oy-vp-tabs {
  display: grid;
  grid-template-columns: repeat(3, 1fr);
  gap: 4px;
  padding: 3px;
  border-radius: 10px;
  background: rgba(6, 8, 16, 0.72);
  border: 1px solid rgba(255, 255, 255, 0.08);
}
.oy-vp-tab-btn {
  appearance: none;
  border: 0;
  background: transparent;
  color: #94a3b8;
  font-size: 11px;
  font-weight: 700;
  padding: 5px 4px;
  border-radius: 7px;
  cursor: pointer;
}
.oy-vp-tab-btn.active {
  background: rgba(203, 166, 247, 0.22);
  color: #f3e8ff;
}

.oy-vp-tools-grid {
  display: grid;
  grid-template-columns: 1fr 1fr;
  gap: 5px;
}
.oy-vp-log-list {
  display: flex;
  flex-direction: column;
  gap: 4px;
  max-height: 210px;
  overflow-y: auto;
}
.oy-vp-log-row {
  display: flex;
  gap: 6px;
  align-items: baseline;
  padding: 4px 7px;
  border-radius: 7px;
  background: rgba(255, 255, 255, 0.04);
  font-size: 11px;
  color: #e2e8f0;
}
.oy-vp-log-turn {
  font-family: var(--oy-font-mono);
  font-size: 9.5px;
  font-weight: 800;
  color: #c084fc;
  flex-shrink: 0;
}

/* ---------- Visual Card-Art Zone Browser Modal ---------- */
.oy-vp-modal-backdrop {
  position: fixed;
  inset: 0;
  z-index: 1500;
  background: rgba(4, 6, 14, 0.78);
  backdrop-filter: blur(6px);
  display: flex;
  align-items: center;
  justify-content: center;
  padding: 18px;
}
.oy-vp-modal {
  width: min(960px, 94vw);
  max-height: 86vh;
  border-radius: 18px;
  background: linear-gradient(180deg, #13162a, #0b0d1a);
  border: 1px solid rgba(203, 166, 247, 0.45);
  box-shadow: 0 24px 64px rgba(0, 0, 0, 0.78);
  display: flex;
  flex-direction: column;
  overflow: hidden;
}
.oy-vp-modal-header {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 10px;
  padding: 12px 16px;
  border-bottom: 1px solid rgba(255, 255, 255, 0.10);
  background: rgba(255, 255, 255, 0.03);
}
.oy-vp-modal-body {
  padding: 12px 16px 16px;
  overflow-y: auto;
  display: flex;
  flex-direction: column;
  gap: 10px;
}
.oy-vp-modal-controls {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 6px;
}
.oy-vp-modal-search {
  flex: 1 1 200px;
  min-width: 160px;
  background: rgba(255, 255, 255, 0.06);
  border: 1px solid rgba(255, 255, 255, 0.16);
  color: #f8fafc;
  border-radius: 9px;
  padding: 6px 10px;
  font-size: 12px;
  outline: none;
}
.oy-vp-modal-search:focus {
  border-color: #c084fc;
}
.oy-vp-modal-grid {
  display: grid;
  grid-template-columns: repeat(auto-fill, minmax(126px, 1fr));
  gap: 10px;
}
.oy-vp-modal-tile {
  border-radius: 10px;
  background: rgba(255, 255, 255, 0.04);
  border: 1px solid rgba(255, 255, 255, 0.10);
  padding: 6px;
  display: flex;
  flex-direction: column;
  gap: 5px;
  transition: border-color 0.14s, transform 0.14s;
}
.oy-vp-modal-tile:hover {
  border-color: rgba(203, 166, 247, 0.65);
  transform: translateY(-2px);
}
.oy-vp-modal-art {
  width: 100%;
  aspect-ratio: 59 / 86;
  border-radius: 6px;
  overflow: hidden;
  cursor: grab;
}
.oy-vp-modal-tile-name {
  font-size: 10.5px;
  font-weight: 700;
  color: #f1f5f9;
  white-space: nowrap;
  overflow: hidden;
  text-overflow: ellipsis;
}
.oy-vp-modal-tile-btns {
  display: grid;
  grid-template-columns: repeat(2, 1fr);
  gap: 3px;
}
.oy-vp-modal-tile-btns .oy-vp-pill-btn {
  font-size: 9.5px;
  padding: 3px 4px;
  text-align: center;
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

  // High-craft inline SVG Yu-Gi-Oh!-style swirling vortex card back (100% offline)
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
    normal: '★',
    effect: '✦',
    ritual: '◈',
    fusion: '⬡',
    synchro: '✧',
    xyz: '✪',
    link: '⬢',
    spell: '❖',
    trap: '▲',
    token: '◎',
  };

  const stateStore = {
    state: null,
    prevLp: { p1: null, p2: null },
    lpDelta: { p1: null, p2: null },
    hoverCard: null,
    pinnedCardId: null,
    inspectorTab: 'log', // 'log' | 'tools' | 'xyz'
    inspectorCollapsed: false,
    modal: null, // { player, zone, query }
    dragCardId: null,
    actionBar: null, // { cardId, x, y }
  };

  function dispatchAction(payload) {
    const root = document.getElementById('oy-playtest-root');
    if (!root) return;
    root.dispatchEvent(new CustomEvent('playtest_action', { detail: payload, bubbles: true }));
  }

  function findCardInState(st, cardId) {
    if (!st || !cardId) return null;
    for (const c of (st.emz || [])) {
      if (c && c.id === cardId) return c;
    }
    for (const pid of ['p1', 'p2']) {
      const p = st.players[pid];
      if (!p) continue;
      for (const list of [p.hand, p.mmz, p.stz]) {
        for (const c of (list || [])) {
          if (c && c.id === cardId) return c;
        }
      }
      if (p.field_zone && p.field_zone.id === cardId) return p.field_zone;
      for (const zKey of ['MAIN_DECK', 'EXTRA_DECK', 'GY', 'BANISHED']) {
        for (const c of ((p.piles && p.piles[zKey]) || [])) {
          if (c && c.id === cardId) return c;
        }
      }
    }
    return null;
  }

  function renderProceduralFrame(cardObj) {
    const frame = cardObj.frame || 'effect';
    const glyph = FRAME_GLYPHS[frame] || '✦';
    const sub = cardObj.api_type || frame;
    const statsHtml = (cardObj.atk !== null && cardObj.atk !== undefined)
      ? '<div class="oy-vp-frame-stats"><span>' + escapeHtml(cardObj.atk) + '</span><span>' +
        escapeHtml(cardObj.def_ !== null && cardObj.def_ !== undefined ? cardObj.def_ : (cardObj.linkval ? 'L-' + cardObj.linkval : 'LINK')) +
        '</span></div>'
      : '<div class="oy-vp-frame-stats"><span>' + escapeHtml(frame.toUpperCase()) + '</span><span></span></div>';

    return (
      '<div class="oy-vp-card-frame frame-' + escapeHtml(frame) + '">' +
        '<div class="oy-vp-frame-title">' + escapeHtml(cardObj.name) + '</div>' +
        '<div class="oy-vp-frame-artbox">' +
          '<div class="oy-vp-frame-glyph">' + glyph + '</div>' +
          '<div class="oy-vp-frame-sub">' + escapeHtml(sub) + '</div>' +
        '</div>' +
        statsHtml +
      '</div>'
    );
  }

  function renderCardFaceContent(cardObj, showFace) {
    if (!showFace) {
      return CARD_BACK_SVG;
    }
    if (cardObj.img) {
      const fb = cardObj.fallback_img ? escapeHtml(cardObj.fallback_img) : '';
      return (
        '<img class="oy-vp-card-art" src="' + escapeHtml(cardObj.img) + '" ' +
          'alt="' + escapeHtml(cardObj.name) + '" data-fb="' + fb + '" ' +
          'onerror="window.OpenYuGiPlaytest.onImgError(this)"/>' +
        '<div class="oy-vp-img-fallback" style="display:none;width:100%;height:100%;">' +
          renderProceduralFrame(cardObj) +
        '</div>'
      );
    }
    return renderProceduralFrame(cardObj);
  }

  function renderCardElement(card, opts) {
    opts = opts || {};
    const isSelected = stateStore.state && stateStore.state.selected_id === card.id;
    const isHidden = !!card.hidden || !!card.face_down;
    const cls = ['oy-vp-card'];
    if (card.is_def && !opts.inHand) cls.push('is-def');
    if (card.xyz_count > 0) cls.push('has-xyz');
    if (isSelected) cls.push('selected');

    let badges = '';
    if (card.xyz_count > 0) badges += '<span class="oy-vp-badge xyz">★' + card.xyz_count + '</span>';
    if (card.total_counters > 0) badges += '<span class="oy-vp-badge ctr">◆' + card.total_counters + '</span>';
    if (card.is_token) badges += '<span class="oy-vp-badge tok">TOK</span>';
    if (isHidden && (card.zone === 'MMZ' || card.zone === 'EMZ' || card.zone === 'STZ' || card.zone === 'FIELD_ZONE')) {
      badges += '<span class="oy-vp-badge pos">' + (card.is_def ? 'SET DEF' : 'SET') + '</span>';
    }

    let atkBar = '';
    if (!isHidden && card.img && card.atk !== null && card.atk !== undefined && (card.zone === 'MMZ' || card.zone === 'EMZ')) {
      const defTxt = card.def_ !== null && card.def_ !== undefined ? card.def_ : 'LINK';
      atkBar = '<div class="oy-vp-atk-bar">' + escapeHtml(card.atk) + '/' + escapeHtml(defTxt) + '</div>';
    }

    const safeLabel = escapeHtml(card.accessible_label || card.name || 'Card');
    return (
      '<button type="button" class="' + cls.join(' ') + '" draggable="true" ' +
        'data-card-id="' + escapeHtml(card.id) + '" ' +
        'title="' + safeLabel + '" aria-label="' + safeLabel + '">' +
        '<div class="oy-vp-card-inner">' +
          renderCardFaceContent(card, !isHidden) +
          (badges ? '<div class="oy-vp-badge-stack">' + badges + '</div>' : '') +
          atkBar +
        '</div>' +
      '</button>'
    );
  }

  function pileDepthShadow(count) {
    if (count <= 0) return 'none';
    if (count <= 3) return '2px 2px 0 rgba(194,142,76,0.5), 0 4px 10px rgba(0,0,0,0.6)';
    if (count <= 15) return '2px 2px 0 rgba(194,142,76,0.55), 4px 4px 0 rgba(92,54,23,0.75), 0 6px 14px rgba(0,0,0,0.65)';
    return '2px 2px 0 rgba(194,142,76,0.6), 4px 4px 0 rgba(120,72,30,0.8), 6px 6px 0 rgba(60,30,12,0.9), 0 8px 18px rgba(0,0,0,0.7)';
  }

  function renderLargePile(player, zone, label, count, topCard, isDeckOut) {
    const showTopArt = (zone === 'GY' || zone === 'BANISHED') && topCard && !topCard.face_down && !topCard.hidden;
    const cardInner = count > 0
      ? (showTopArt ? renderCardFaceContent(topCard, true) : CARD_BACK_SVG)
      : '<div style="width:100%;height:100%;display:flex;align-items:center;justify-content:center;font-size:9px;font-weight:800;color:' +
        (isDeckOut ? '#fda4af' : '#64748b') + ';text-align:center;">' + (isDeckOut ? 'DECK<br>OUT' : 'EMPTY') + '</div>';

    return (
      '<button type="button" class="oy-vp-pile ' + (isDeckOut ? 'deck-out' : '') + '" ' +
        'data-pile-player="' + player + '" data-pile-zone="' + zone + '" ' +
        'data-drop-player="' + player + '" data-drop-zone="' + zone + '" ' +
        'aria-label="' + escapeHtml(player.toUpperCase() + ' ' + label + ' (' + count + ')') + '">' +
        '<span class="oy-vp-pile-badge-top">' + escapeHtml(label) + '</span>' +
        '<div class="oy-vp-pile-card-wrap" style="--pile-depth:' + pileDepthShadow(count) + ';">' + cardInner + '</div>' +
        '<span class="oy-vp-pile-count">' + count + '</span>' +
      '</button>'
    );
  }

  function renderCompactPile(player, zone, label, count, topCard) {
    const showTopArt = count > 0 && topCard && !topCard.face_down && !topCard.hidden;
    const thumb = count > 0
      ? (showTopArt ? renderCardFaceContent(topCard, true) : CARD_BACK_SVG)
      : '';
    return (
      '<button type="button" class="oy-vp-pile compact" ' +
        'data-pile-player="' + player + '" data-pile-zone="' + zone + '" ' +
        'data-drop-player="' + player + '" data-drop-zone="' + zone + '" ' +
        'aria-label="' + escapeHtml(player.toUpperCase() + ' ' + label + ' (' + count + ')') + '">' +
        '<div class="oy-vp-pile-thumb">' + thumb + '</div>' +
        '<div class="oy-vp-pile-meta"><span class="oy-vp-pile-label">' + escapeHtml(label) + '</span></div>' +
        '<span class="oy-vp-pile-count">' + count + '</span>' +
      '</button>'
    );
  }

  function renderSlot(player, zone, slotIndex, card, code, extraCls, pendTag) {
    const cls = ['oy-vp-slot', player + '-zone'];
    if (extraCls) cls.push(extraCls);
    const selected = stateStore.state && stateStore.state.selected_id;
    if (!card && selected) cls.push('drop-ready');

    let inner = '';
    if (pendTag) {
      inner += '<span class="oy-vp-pend-tag ' + pendTag.side + '">' + escapeHtml(pendTag.text) + '</span>';
    }
    if (card) {
      inner += renderCardElement(card, { inHand: false });
    } else {
      inner += '<div class="oy-vp-slot-watermark"><span class="oy-vp-slot-code">' + escapeHtml(code) + '</span></div>';
    }
    const slotAttr = (slotIndex !== null && slotIndex !== undefined) ? ' data-drop-slot="' + slotIndex + '"' : '';
    return (
      '<div class="' + cls.join(' ') + '" data-drop-player="' + player + '" data-drop-zone="' + zone + '"' + slotAttr + '>' +
        inner +
      '</div>'
    );
  }

  function renderHandTray(st, player, isBottom) {
    const board = st.players[player];
    const sideCls = player === 'p1' ? 'p1-side' : 'p2-side';
    const hand = board.hand || [];
    const n = hand.length;
    const overlap = n > 7 ? -22 : (n > 5 ? -14 : -6);

    let cardsHtml = '';
    if (n === 0) {
      cardsHtml = '<span class="oy-vp-hand-empty">Hand empty — click Draw or drag a card here</span>';
    } else {
      const mid = (n - 1) / 2;
      for (let i = 0; i < n; i++) {
        const offset = i - mid;
        const rot = isBottom ? (offset * 2.6) : (-offset * 2.0);
        const y = Math.abs(offset) * (isBottom ? 2.4 : -1.8);
        cardsHtml +=
          '<div class="oy-vp-hand-slot" style="--fan-rot:' + rot.toFixed(1) + 'deg;--fan-y:' + y.toFixed(1) + 'px;--fan-overlap:' + overlap + 'px;--fan-z:' + (i + 1) + ';">' +
            renderCardElement(hand[i], { inHand: true }) +
          '</div>';
      }
    }

    const deckEmpty = board.counts.main_deck === 0;
    return (
      '<div class="oy-vp-hand-tray ' + sideCls + '" data-drop-player="' + player + '" data-drop-zone="HAND">' +
        '<div class="oy-vp-hand-header">' +
          '<div class="oy-vp-hand-title">' +
            '<span>' + escapeHtml(player.toUpperCase()) + ' · ' + escapeHtml(board.deck_name) + '</span>' +
            '<span class="oy-vp-hand-pill">' + n + ' in hand</span>' +
          '</div>' +
          '<div class="oy-vp-hand-actions">' +
            '<button type="button" class="oy-vp-mini-btn ' + (isBottom ? 'accent' : '') + '" ' +
              'data-act="draw" data-player="' + player + '" ' + (deckEmpty ? 'disabled' : '') + '>' +
              (isBottom ? 'Draw (D)' : 'Draw') +
            '</button>' +
            '<button type="button" class="oy-vp-mini-btn" data-act="shuffle" data-player="' + player + '" ' + (deckEmpty ? 'disabled' : '') + '>Shuffle</button>' +
            '<button type="button" class="oy-vp-mini-btn" data-act="spawn_token" data-player="' + player + '">+ Token</button>' +
          '</div>' +
        '</div>' +
        '<div class="oy-vp-hand-fan">' + cardsHtml + '</div>' +
      '</div>'
    );
  }

  function renderLpPanel(st, player) {
    const board = st.players[player];
    const pct = Math.max(0, Math.min(100, (board.lp / 8000) * 100));
    const activeCls = st.active_player === player ? ' active-turn' : '';
    const delta = stateStore.lpDelta[player];
    let deltaHtml = '';
    if (delta && delta.val !== 0) {
      const sign = delta.val > 0 ? '+' : '';
      deltaHtml = '<span class="oy-vp-lp-delta ' + (delta.val > 0 ? 'pos' : 'neg') + '">' + sign + delta.val + '</span>';
    }

    return (
      '<div class="oy-vp-lp-panel ' + player + activeCls + '">' +
        deltaHtml +
        '<div class="oy-vp-lp-top">' +
          '<span class="oy-vp-lp-name">' + escapeHtml(player.toUpperCase() + ' · ' + board.deck_name) + '</span>' +
          '<span class="oy-vp-lp-value">' + board.lp + '</span>' +
        '</div>' +
        '<div class="oy-vp-lp-bar-track"><div class="oy-vp-lp-bar-fill" style="width:' + pct.toFixed(1) + '%;"></div></div>' +
        '<div class="oy-vp-lp-btns">' +
          '<button type="button" class="oy-vp-lp-btn neg" data-act="lp" data-player="' + player + '" data-delta="-1000">-1000</button>' +
          '<button type="button" class="oy-vp-lp-btn neg" data-act="lp" data-player="' + player + '" data-delta="-500">-500</button>' +
          '<button type="button" class="oy-vp-lp-btn neg" data-act="lp" data-player="' + player + '" data-delta="-100">-100</button>' +
          '<button type="button" class="oy-vp-lp-btn pos" data-act="lp" data-player="' + player + '" data-delta="100">+100</button>' +
          '<button type="button" class="oy-vp-lp-btn pos" data-act="lp" data-player="' + player + '" data-delta="500">+500</button>' +
          '<button type="button" class="oy-vp-lp-btn pos" data-act="lp" data-player="' + player + '" data-delta="1000">+1000</button>' +
          '<button type="button" class="oy-vp-lp-btn half" data-act="lp_half" data-player="' + player + '" title="Halve LP">½</button>' +
        '</div>' +
      '</div>'
    );
  }

  function renderCenterBridge(st) {
    const botP = st.bottom_player;
    const topP = st.top_player;
    const phasesHtml = (st.phase_order || []).map(function (ph) {
      const act = st.phase === ph ? ' active' : '';
      return '<button type="button" class="oy-vp-phase-btn' + act + '" data-act="set_phase" data-phase="' + escapeHtml(ph) + '">' + escapeHtml(ph) + '</button>';
    }).join('');

    return (
      '<div class="oy-vp-center-bridge">' +
        renderLpPanel(st, botP) +
        renderSlot(botP, 'EMZ', 0, st.emz[0], 'EMZ L', 'emz-zone') +
        '<div class="oy-vp-phase-hub">' +
          '<div class="oy-vp-turn-banner">' +
            '<span class="oy-vp-turn-pill">T' + st.turn + ' · ' + escapeHtml(st.active_player.toUpperCase()) + '</span>' +
            '<button type="button" class="oy-vp-endturn-btn" data-act="next_turn">End Turn →</button>' +
          '</div>' +
          '<div class="oy-vp-phase-strip">' + phasesHtml + '</div>' +
        '</div>' +
        renderSlot(botP, 'EMZ', 1, st.emz[1], 'EMZ R', 'emz-zone') +
        renderLpPanel(st, topP) +
      '</div>'
    );
  }

  function renderPlaymat(st) {
    const topP = st.top_player;
    const botP = st.bottom_player;
    const topB = st.players[topP];
    const botB = st.players[botP];

    const topDeckOut = topB.counts.main_deck === 0 && !(st.is_solo && topP === 'p2');
    const botDeckOut = botB.counts.main_deck === 0 && !(st.is_solo && botP === 'p2');

    // Row 1 (Top Backrow): [Main Deck] [STZ 0..4] [Extra Deck]
    let row1 = renderLargePile(topP, 'MAIN_DECK', topP.toUpperCase() + ' DECK', topB.counts.main_deck, null, topDeckOut);
    for (let i = 0; i < 5; i++) {
      const pend = i === 0 ? { side: 'left', text: '◀ P' } : (i === 4 ? { side: 'right', text: 'P ▶' } : null);
      row1 += renderSlot(topP, 'STZ', i, topB.stz[i], 'S&T ' + (i + 1), '', pend);
    }
    row1 += renderLargePile(topP, 'EXTRA_DECK', 'EXTRA', topB.counts.extra_deck, null, false);

    // Row 2 (Top Monsters): [GY/Banish] [MMZ 0..4] [Field]
    let row2 =
      '<div class="oy-vp-pile-pair">' +
        renderCompactPile(topP, 'GY', 'GY', topB.counts.gy, topB.gy_top) +
        renderCompactPile(topP, 'BANISHED', 'BANISH', topB.counts.banished, topB.banished_top) +
      '</div>';
    for (let i = 0; i < 5; i++) {
      row2 += renderSlot(topP, 'MMZ', i, topB.mmz[i], 'MMZ ' + (i + 1), '');
    }
    row2 += renderSlot(topP, 'FIELD_ZONE', null, topB.field_zone, 'FIELD', 'field-zone');

    // Row 4 (Bottom Monsters): [Field] [MMZ 0..4] [GY/Banish]
    let row4 = renderSlot(botP, 'FIELD_ZONE', null, botB.field_zone, 'FIELD', 'field-zone');
    for (let i = 0; i < 5; i++) {
      row4 += renderSlot(botP, 'MMZ', i, botB.mmz[i], 'MMZ ' + (i + 1), '');
    }
    row4 +=
      '<div class="oy-vp-pile-pair">' +
        renderCompactPile(botP, 'GY', 'GY', botB.counts.gy, botB.gy_top) +
        renderCompactPile(botP, 'BANISHED', 'BANISH', botB.counts.banished, botB.banished_top) +
      '</div>';

    // Row 5 (Bottom Backrow): [Extra Deck] [STZ 0..4] [Main Deck]
    let row5 = renderLargePile(botP, 'EXTRA_DECK', 'EXTRA', botB.counts.extra_deck, null, false);
    for (let i = 0; i < 5; i++) {
      const pend = i === 0 ? { side: 'left', text: '◀ P' } : (i === 4 ? { side: 'right', text: 'P ▶' } : null);
      row5 += renderSlot(botP, 'STZ', i, botB.stz[i], 'S&T ' + (i + 1), '', pend);
    }
    row5 += renderLargePile(botP, 'MAIN_DECK', botP.toUpperCase() + ' DECK', botB.counts.main_deck, null, botDeckOut);

    return (
      '<div class="oy-vp-playmat">' +
        renderHandTray(st, topP, false) +
        '<div class="oy-vp-grid-wrap"><div class="oy-vp-grid">' +
          '<div class="oy-vp-row">' + row1 + '</div>' +
          '<div class="oy-vp-row">' + row2 + '</div>' +
          renderCenterBridge(st) +
          '<div class="oy-vp-row">' + row4 + '</div>' +
          '<div class="oy-vp-row">' + row5 + '</div>' +
        '</div></div>' +
        renderHandTray(st, botP, true) +
      '</div>'
    );
  }

  function resolveInspectorCard(st) {
    if (stateStore.hoverCard) return stateStore.hoverCard;
    if (stateStore.pinnedCardId) {
      const found = findCardInState(st, stateStore.pinnedCardId);
      if (found) return found;
    }
    if (st.selected_id) {
      const sel = findCardInState(st, st.selected_id);
      if (sel) return sel;
    }
    return null;
  }

  function renderZoomInspectorContent(card) {
    if (!card) {
      return (
        '<div class="oy-vp-zoom-card">' +
          '<div class="oy-vp-zoom-art-wrap">' + CARD_BACK_SVG + '</div>' +
          '<div class="oy-vp-zoom-name">Card Inspector</div>' +
          '<div class="oy-vp-zoom-desc">Hover or click any card on the board, in hand, or in a zone browser to inspect full artwork, stats, and effect text. Drag cards directly onto any slot or pile.</div>' +
        '</div>'
      );
    }

    // If hidden opponent card (no peek), show masked view
    if ((card.hidden || card.face_down) && !card.peek) {
      return (
        '<div class="oy-vp-zoom-card">' +
          '<div class="oy-vp-zoom-art-wrap">' + CARD_BACK_SVG + '</div>' +
          '<div class="oy-vp-zoom-name">' + escapeHtml(card.accessible_label || 'Hidden card') + '</div>' +
          '<div class="oy-vp-zoom-desc">Face-down or hidden opponent card.</div>' +
        '</div>'
      );
    }

    const view = card.peek ? Object.assign({}, card, card.peek) : card;
    const peekTag = card.peek ? '<span class="oy-vp-zoom-chip" style="color:#fde68a;">PEEK (FD)</span>' : '';
    const chips = [
      peekTag,
      view.api_type ? '<span class="oy-vp-zoom-chip">' + escapeHtml(view.api_type) + '</span>' : '',
      view.attribute ? '<span class="oy-vp-zoom-chip">' + escapeHtml(view.attribute) + '</span>' : '',
      view.race ? '<span class="oy-vp-zoom-chip">' + escapeHtml(view.race) + '</span>' : '',
      view.level ? '<span class="oy-vp-zoom-chip">LV/RK ' + escapeHtml(view.level) + '</span>' : '',
      view.linkval ? '<span class="oy-vp-zoom-chip">LINK-' + escapeHtml(view.linkval) + '</span>' : '',
      view.scale !== null && view.scale !== undefined ? '<span class="oy-vp-zoom-chip">SCALE ' + escapeHtml(view.scale) + '</span>' : '',
    ].filter(Boolean).join('');

    const stats = (view.atk !== null && view.atk !== undefined)
      ? 'ATK ' + view.atk + ' / ' + (view.def_ !== null && view.def_ !== undefined ? 'DEF ' + view.def_ : 'LINK')
      : (view.frame || '').toUpperCase();

    return (
      '<div class="oy-vp-zoom-card">' +
        '<div class="oy-vp-zoom-art-wrap">' + renderCardFaceContent(view, true) + '</div>' +
        '<div class="oy-vp-zoom-name">' + escapeHtml(view.name) + '</div>' +
        (chips ? '<div class="oy-vp-zoom-meta">' + chips + '</div>' : '') +
        '<div class="oy-vp-zoom-stats">' + escapeHtml(stats) + '</div>' +
        (view.desc ? '<div class="oy-vp-zoom-desc">' + escapeHtml(view.desc) + '</div>' : '') +
      '</div>'
    );
  }

  function renderInspectorPanel(st) {
    if (stateStore.inspectorCollapsed) return '';
    const zoomCard = resolveInspectorCard(st);
    const tab = stateStore.inspectorTab;
    const botP = st.bottom_player;

    let tabBody = '';
    if (tab === 'log') {
      const logs = (st.log || []).map(function (entry) {
        return (
          '<div class="oy-vp-log-row">' +
            '<span class="oy-vp-log-turn">' + escapeHtml(entry.turn_label) + '</span>' +
            '<span>' + escapeHtml(entry.message) + '</span>' +
          '</div>'
        );
      }).join('') || '<div style="font-size:11px;color:#64748b;padding:8px;">No actions yet.</div>';
      tabBody =
        '<div style="display:flex;justify-content:space-between;align-items:center;margin-bottom:4px;">' +
          '<span style="font-size:10px;font-weight:800;letter-spacing:0.08em;color:#94a3b8;">ACTION LOG</span>' +
          '<button type="button" class="oy-vp-mini-btn" data-act="clear_log">Clear</button>' +
        '</div>' +
        '<div class="oy-vp-log-list">' + logs + '</div>';
    } else if (tab === 'tools') {
      tabBody =
        '<div class="oy-vp-tools-grid">' +
          '<button type="button" class="oy-vp-pill-btn" data-act="flip_coin">Coin: ' + escapeHtml(st.last_coin || '—') + '</button>' +
          '<button type="button" class="oy-vp-pill-btn" data-act="roll_die">Die d6: ' + escapeHtml(st.last_die !== null && st.last_die !== undefined ? st.last_die : '—') + '</button>' +
          '<button type="button" class="oy-vp-pill-btn" data-act="undo" ' + (st.can_undo ? '' : 'disabled') + '>↶ Undo (Z)</button>' +
          '<button type="button" class="oy-vp-pill-btn" data-act="redo" ' + (st.can_redo ? '' : 'disabled') + '>↷ Redo (Y)</button>' +
          '<button type="button" class="oy-vp-pill-btn primary" data-act="excavate" data-player="' + botP + '" data-count="3">Excavate 3 (' + botP.toUpperCase() + ')</button>' +
          '<button type="button" class="oy-vp-pill-btn" data-act="mill" data-player="' + botP + '" data-count="1">Mill 1 (' + botP.toUpperCase() + ')</button>' +
          '<button type="button" class="oy-vp-pill-btn" data-act="spawn_token" data-player="p1">+ P1 Token</button>' +
          '<button type="button" class="oy-vp-pill-btn" data-act="spawn_token" data-player="p2">+ P2 Token</button>' +
        '</div>' +
        '<div style="font-size:10px;color:#94a3b8;margin-top:6px;line-height:1.45;">' +
          'Keys: <b>D</b> Draw · <b>Space</b> Phase · <b>Z/Y</b> Undo/Redo · <b>F</b> Flip · <b>P</b> ATK/DEF · <b>G</b> GY · <b>B</b> Banish · <b>H</b> Hand' +
        '</div>';
    } else {
      const sel = st.selected_id ? findCardInState(st, st.selected_id) : null;
      if (!sel) {
        tabBody = '<div style="font-size:11px;color:#94a3b8;padding:8px;">Click any monster on the field to attach or detach Xyz materials and manage counters.</div>';
      } else {
        const mats = sel.xyz_materials || [];
        const matsHtml = mats.map(function (m) {
          return (
            '<div style="display:flex;align-items:center;justify-content:space-between;gap:6px;padding:4px 6px;border-radius:7px;background:rgba(255,255,255,0.05);">' +
              '<span style="font-size:11px;font-weight:700;color:#f1f5f9;overflow:hidden;text-overflow:ellipsis;white-space:nowrap;">' + escapeHtml(m.name) + '</span>' +
              '<div style="display:flex;gap:3px;flex-shrink:0;">' +
                '<button type="button" class="oy-vp-pill-btn" data-act="detach_xyz" data-mat-id="' + escapeHtml(m.id) + '" data-zone="GY">→GY</button>' +
                '<button type="button" class="oy-vp-pill-btn" data-act="detach_xyz" data-mat-id="' + escapeHtml(m.id) + '" data-zone="HAND">→Hand</button>' +
              '</div>' +
            '</div>'
          );
        }).join('') || '<div style="font-size:11px;color:#64748b;">No attached Xyz materials.</div>';

        const ownerGy = (st.players[sel.controller] && st.players[sel.controller].piles && st.players[sel.controller].piles.GY) || [];
        const topGy = ownerGy[0];
        const canAttach = (sel.zone === 'MMZ' || sel.zone === 'EMZ') && !sel.is_token && topGy;
        tabBody =
          '<div style="display:flex;flex-direction:column;gap:6px;">' +
            '<div style="font-size:11px;font-weight:800;color:#fde68a;">' + escapeHtml(sel.accessible_label) + ' · Counters: ' + sel.total_counters + '</div>' +
            (canAttach
              ? '<button type="button" class="oy-vp-pill-btn primary" data-act="attach_xyz" data-src-id="' + escapeHtml(topGy.id) + '" data-target-id="' + escapeHtml(sel.id) + '">Attach Top GY (' + escapeHtml(topGy.name.slice(0, 18)) + ')</button>'
              : '') +
            matsHtml +
          '</div>';
      }
    }

    return (
      '<aside class="oy-vp-inspector">' +
        '<div id="oy-vp-zoom-slot">' + renderZoomInspectorContent(zoomCard) + '</div>' +
        '<div class="oy-vp-tabs">' +
          '<button type="button" class="oy-vp-tab-btn ' + (tab === 'log' ? 'active' : '') + '" data-tab="log">Log</button>' +
          '<button type="button" class="oy-vp-tab-btn ' + (tab === 'tools' ? 'active' : '') + '" data-tab="tools">Tools</button>' +
          '<button type="button" class="oy-vp-tab-btn ' + (tab === 'xyz' ? 'active' : '') + '" data-tab="xyz">Xyz / Card</button>' +
        '</div>' +
        '<div>' + tabBody + '</div>' +
      '</aside>'
    );
  }

  function renderFloatingActionBar(st) {
    if (!stateStore.actionBar || !st) return '';
    const card = findCardInState(st, stateStore.actionBar.cardId);
    if (!card) return '';

    const onField = card.zone === 'MMZ' || card.zone === 'EMZ' || card.zone === 'STZ' || card.zone === 'FIELD_ZONE';
    const inHand = card.zone === 'HAND';
    const ownerGy = (st.players[card.controller] && st.players[card.controller].piles && st.players[card.controller].piles.GY) || [];
    const topGy = ownerGy[0];

    const pills = [];
    if (inHand) {
      pills.push('<button type="button" class="oy-vp-pill-btn primary" data-act="move" data-card-id="' + escapeHtml(card.id) + '" data-player="' + card.controller + '" data-zone="MMZ" data-position="ATK">Summon ATK</button>');
      pills.push('<button type="button" class="oy-vp-pill-btn" data-act="move" data-card-id="' + escapeHtml(card.id) + '" data-player="' + card.controller + '" data-zone="MMZ" data-position="DEF">Summon DEF</button>');
      pills.push('<button type="button" class="oy-vp-pill-btn" data-act="move" data-card-id="' + escapeHtml(card.id) + '" data-player="' + card.controller + '" data-zone="MMZ" data-position="FACE_DOWN_DEF" data-fd="1">Set Monster</button>');
      pills.push('<button type="button" class="oy-vp-pill-btn" data-act="move" data-card-id="' + escapeHtml(card.id) + '" data-player="' + card.controller + '" data-zone="STZ">Activate S/T</button>');
      pills.push('<button type="button" class="oy-vp-pill-btn" data-act="move" data-card-id="' + escapeHtml(card.id) + '" data-player="' + card.controller + '" data-zone="STZ" data-fd="1">Set S/T</button>');
      pills.push('<button type="button" class="oy-vp-pill-btn" data-act="move" data-card-id="' + escapeHtml(card.id) + '" data-player="' + card.controller + '" data-zone="FIELD_ZONE">Field</button>');
    }
    if (onField) {
      pills.push('<button type="button" class="oy-vp-pill-btn primary" data-act="set_pos" data-card-id="' + escapeHtml(card.id) + '" data-position="ATK">ATK</button>');
      pills.push('<button type="button" class="oy-vp-pill-btn" data-act="set_pos" data-card-id="' + escapeHtml(card.id) + '" data-position="DEF">DEF</button>');
      pills.push('<button type="button" class="oy-vp-pill-btn" data-act="flip" data-card-id="' + escapeHtml(card.id) + '">Flip (F)</button>');
      pills.push('<button type="button" class="oy-vp-pill-btn warn" data-act="counter" data-card-id="' + escapeHtml(card.id) + '" data-delta="1">+Counter</button>');
      if (card.total_counters > 0) {
        pills.push('<button type="button" class="oy-vp-pill-btn" data-act="counter" data-card-id="' + escapeHtml(card.id) + '" data-delta="-1">-Counter</button>');
      }
      if ((card.zone === 'MMZ' || card.zone === 'EMZ') && !card.is_token && topGy) {
        pills.push('<button type="button" class="oy-vp-pill-btn" data-act="attach_xyz" data-src-id="' + escapeHtml(topGy.id) + '" data-target-id="' + escapeHtml(card.id) + '">Attach Xyz</button>');
      }
      if (card.xyz_count > 0) {
        const lastMat = card.xyz_materials[card.xyz_materials.length - 1];
        pills.push('<button type="button" class="oy-vp-pill-btn warn" data-act="detach_xyz" data-mat-id="' + escapeHtml(lastMat.id) + '" data-zone="GY">Detach →GY</button>');
      }
    }
    if (card.is_token) {
      pills.push('<button type="button" class="oy-vp-pill-btn danger" data-act="remove_token" data-card-id="' + escapeHtml(card.id) + '">Remove Token</button>');
    } else {
      pills.push('<button type="button" class="oy-vp-pill-btn" data-act="move" data-card-id="' + escapeHtml(card.id) + '" data-player="' + card.owner + '" data-zone="GY">GY (G)</button>');
      pills.push('<button type="button" class="oy-vp-pill-btn" data-act="move" data-card-id="' + escapeHtml(card.id) + '" data-player="' + card.owner + '" data-zone="BANISHED">Banish (B)</button>');
      pills.push('<button type="button" class="oy-vp-pill-btn" data-act="move" data-card-id="' + escapeHtml(card.id) + '" data-player="' + card.owner + '" data-zone="BANISHED" data-fd="1">Banish FD</button>');
      if (!inHand) {
        pills.push('<button type="button" class="oy-vp-pill-btn" data-act="move" data-card-id="' + escapeHtml(card.id) + '" data-player="' + card.owner + '" data-zone="HAND">Hand (H)</button>');
      }
      pills.push('<button type="button" class="oy-vp-pill-btn" data-act="move" data-card-id="' + escapeHtml(card.id) + '" data-player="' + card.owner + '" data-zone="MAIN_DECK" data-deck-pos="top">Deck Top</button>');
      pills.push('<button type="button" class="oy-vp-pill-btn" data-act="move" data-card-id="' + escapeHtml(card.id) + '" data-player="' + card.owner + '" data-zone="MAIN_DECK" data-deck-pos="bottom">Deck Bot</button>');
      pills.push('<button type="button" class="oy-vp-pill-btn" data-act="move" data-card-id="' + escapeHtml(card.id) + '" data-player="' + card.owner + '" data-zone="EXTRA_DECK">Extra</button>');
    }

    const left = Math.max(12, Math.min(window.innerWidth - 540, stateStore.actionBar.x - 180));
    const top = Math.max(12, Math.min(window.innerHeight - 130, stateStore.actionBar.y + 14));

    return (
      '<div class="oy-vp-action-bar" style="left:' + left + 'px;top:' + top + 'px;">' +
        '<div class="oy-vp-action-bar-head">' +
          '<span class="oy-vp-action-bar-title">' + escapeHtml(card.accessible_label) + ' · ' + escapeHtml(card.zone) + ' (' + escapeHtml(card.position) + ')</span>' +
          '<button type="button" class="oy-vp-mini-btn" data-close-bar="1">✕</button>' +
        '</div>' +
        '<div class="oy-vp-action-pills">' + pills.join('') + '</div>' +
      '</div>'
    );
  }

  function renderZoneModal(st) {
    if (!stateStore.modal || !st) return '';
    const m = stateStore.modal;
    const board = st.players[m.player];
    if (!board) return '';
    const allCards = (board.piles && board.piles[m.zone]) || [];
    const q = (m.query || '').trim().toLowerCase();
    const filtered = allCards.filter(function (c) {
      if (!q) return true;
      const nm = (c.peek ? c.peek.name : c.name) || '';
      return nm.toLowerCase().indexOf(q) !== -1;
    });

    const switcherPiles = [
      ['p1', 'MAIN_DECK', 'P1 Deck'],
      ['p1', 'EXTRA_DECK', 'P1 Extra'],
      ['p1', 'GY', 'P1 GY'],
      ['p1', 'BANISHED', 'P1 Ban'],
      ['p2', 'MAIN_DECK', 'P2 Deck'],
      ['p2', 'EXTRA_DECK', 'P2 Extra'],
      ['p2', 'GY', 'P2 GY'],
      ['p2', 'BANISHED', 'P2 Ban'],
    ];

    const switcherHtml = switcherPiles.map(function (item) {
      const cnt = ((st.players[item[0]].piles || {})[item[1]] || []).length;
      const act = (m.player === item[0] && m.zone === item[1]) ? ' accent' : '';
      return '<button type="button" class="oy-vp-mini-btn' + act + '" data-pile-player="' + item[0] + '" data-pile-zone="' + item[1] + '">' +
        item[2] + ' (' + cnt + ')</button>';
    }).join('');

    let deckTools = '';
    if (m.zone === 'MAIN_DECK') {
      deckTools =
        '<button type="button" class="oy-vp-mini-btn accent" data-act="shuffle" data-player="' + m.player + '">Shuffle</button>' +
        '<button type="button" class="oy-vp-mini-btn" data-act="mill" data-player="' + m.player + '" data-count="1">Mill 1</button>' +
        '<button type="button" class="oy-vp-mini-btn gold" data-act="excavate" data-player="' + m.player + '" data-count="3">Excavate 3</button>';
    }

    let shuffleBanner = '';
    if (m.zone === 'MAIN_DECK' && board.deck_searched) {
      shuffleBanner =
        '<div style="display:flex;align-items:center;justify-content:space-between;padding:7px 10px;border-radius:10px;background:rgba(245,158,11,0.16);border:1px solid rgba(245,158,11,0.5);">' +
          '<span style="font-size:11.5px;font-weight:700;color:#fde68a;">Main Deck viewed — shuffle after searching?</span>' +
          '<button type="button" class="oy-vp-mini-btn gold" data-act="shuffle" data-player="' + m.player + '">Shuffle Now</button>' +
        '</div>';
    }

    let excavateHtml = '';
    if (st.excavated && st.excavated.player === m.player && st.excavated.cards.length > 0) {
      const exTiles = st.excavated.cards.map(function (c) {
        return (
          '<div class="oy-vp-modal-tile" style="border-color:rgba(56,189,248,0.55);">' +
            '<div class="oy-vp-modal-art" data-card-id="' + escapeHtml(c.id) + '" draggable="true">' + renderCardFaceContent(c, true) + '</div>' +
            '<div class="oy-vp-modal-tile-name">' + escapeHtml(c.name) + '</div>' +
            '<div class="oy-vp-modal-tile-btns">' +
              '<button type="button" class="oy-vp-pill-btn primary" data-act="move" data-card-id="' + escapeHtml(c.id) + '" data-player="' + m.player + '" data-zone="HAND">Hand</button>' +
              '<button type="button" class="oy-vp-pill-btn" data-act="move" data-card-id="' + escapeHtml(c.id) + '" data-player="' + m.player + '" data-zone="GY">GY</button>' +
              '<button type="button" class="oy-vp-pill-btn" data-act="move" data-card-id="' + escapeHtml(c.id) + '" data-player="' + m.player + '" data-zone="MAIN_DECK" data-deck-pos="bottom">Deck Bot</button>' +
              '<button type="button" class="oy-vp-pill-btn" data-act="move" data-card-id="' + escapeHtml(c.id) + '" data-player="' + m.player + '" data-zone="BANISHED">Banish</button>' +
            '</div>' +
          '</div>'
        );
      }).join('');
      excavateHtml =
        '<div style="padding:8px;border-radius:12px;background:rgba(56,189,248,0.09);border:1px solid rgba(56,189,248,0.38);">' +
          '<div style="font-size:11px;font-weight:800;color:#7dd3fc;margin-bottom:6px;">EXCAVATED TOP ' + st.excavated.cards.length + '</div>' +
          '<div class="oy-vp-modal-grid">' + exTiles + '</div>' +
        '</div>';
    }

    const tilesHtml = filtered.map(function (c) {
      const showFace = !c.hidden || !!c.peek;
      const view = c.peek ? Object.assign({}, c, c.peek) : c;
      const titleText = showFace ? (view.name + (c.face_down ? ' [FD]' : '')) : c.accessible_label;
      return (
        '<div class="oy-vp-modal-tile">' +
          '<div class="oy-vp-modal-art" data-card-id="' + escapeHtml(c.id) + '" draggable="true">' +
            renderCardFaceContent(view, showFace) +
          '</div>' +
          '<div class="oy-vp-modal-tile-name" title="' + escapeHtml(titleText) + '">' + escapeHtml(titleText) + '</div>' +
          '<div class="oy-vp-modal-tile-btns">' +
            '<button type="button" class="oy-vp-pill-btn primary" data-act="move" data-card-id="' + escapeHtml(c.id) + '" data-player="' + m.player + '" data-zone="HAND">To Hand</button>' +
            '<button type="button" class="oy-vp-pill-btn" data-act="move" data-card-id="' + escapeHtml(c.id) + '" data-player="' + m.player + '" data-zone="MMZ" data-position="ATK">Summon ATK</button>' +
            '<button type="button" class="oy-vp-pill-btn" data-act="move" data-card-id="' + escapeHtml(c.id) + '" data-player="' + m.player + '" data-zone="MMZ" data-position="FACE_DOWN_DEF" data-fd="1">Set DEF</button>' +
            (m.zone === 'EXTRA_DECK'
              ? '<button type="button" class="oy-vp-pill-btn warn" data-act="move" data-card-id="' + escapeHtml(c.id) + '" data-player="' + m.player + '" data-zone="EMZ">To EMZ</button>'
              : (m.zone !== 'GY'
                ? '<button type="button" class="oy-vp-pill-btn" data-act="move" data-card-id="' + escapeHtml(c.id) + '" data-player="' + m.player + '" data-zone="GY">To GY</button>'
                : '<button type="button" class="oy-vp-pill-btn" data-act="move" data-card-id="' + escapeHtml(c.id) + '" data-player="' + m.player + '" data-zone="BANISHED">Banish</button>')) +
            '<button type="button" class="oy-vp-pill-btn" data-act="move" data-card-id="' + escapeHtml(c.id) + '" data-player="' + m.player + '" data-zone="MAIN_DECK" data-deck-pos="top">Deck Top</button>' +
            '<button type="button" class="oy-vp-pill-btn" data-act="move" data-card-id="' + escapeHtml(c.id) + '" data-player="' + m.player + '" data-zone="MAIN_DECK" data-deck-pos="bottom">Deck Bot</button>' +
          '</div>' +
        '</div>'
      );
    }).join('') || '<div style="font-size:12px;color:#64748b;padding:18px;text-align:center;">No cards in this zone.</div>';

    return (
      '<div class="oy-vp-modal-backdrop" data-close-modal="1">' +
        '<div class="oy-vp-modal">' +
          '<div class="oy-vp-modal-header">' +
            '<div style="font-size:14px;font-weight:800;color:#f8fafc;">' +
              escapeHtml(m.player.toUpperCase() + ' · ' + m.zone.replace('_', ' ')) + ' (' + allCards.length + ')' +
            '</div>' +
            '<button type="button" class="oy-vp-mini-btn" data-close-modal="1">Close (Esc)</button>' +
          '</div>' +
          '<div class="oy-vp-modal-body">' +
            '<div class="oy-vp-modal-controls">' + switcherHtml + '</div>' +
            '<div class="oy-vp-modal-controls">' +
              '<input type="text" class="oy-vp-modal-search" id="oy-vp-modal-search-input" placeholder="Filter cards by name…" value="' + escapeHtml(m.query || '') + '" />' +
              deckTools +
            '</div>' +
            shuffleBanner +
            excavateHtml +
            '<div class="oy-vp-modal-grid">' + tilesHtml + '</div>' +
          '</div>' +
        '</div>' +
      '</div>'
    );
  }

  function renderAll() {
    const mount = document.getElementById('oy-playtest-board-mount');
    const st = stateStore.state;
    if (!mount || !st) return;

    const activeEl = document.activeElement;
    const preserveSearch = activeEl && activeEl.id === 'oy-vp-modal-search-input';
    const selStart = preserveSearch ? activeEl.selectionStart : null;

    const shellCls = 'oy-vp-shell' + (stateStore.inspectorCollapsed ? ' inspector-collapsed' : '');
    mount.innerHTML =
      '<div class="' + shellCls + '">' +
        renderPlaymat(st) +
        renderInspectorPanel(st) +
      '</div>' +
      renderFloatingActionBar(st) +
      renderZoneModal(st);

    if (preserveSearch) {
      const inp = document.getElementById('oy-vp-modal-search-input');
      if (inp) {
        inp.focus();
        if (selStart !== null) inp.setSelectionRange(selStart, selStart);
      }
    }
  }

  function updateZoomOnly(card) {
    const slot = document.getElementById('oy-vp-zoom-slot');
    if (slot) {
      slot.innerHTML = renderZoomInspectorContent(card);
    }
  }

  function bindEventsOnce() {
    if (window.__oyVisualBoardBound) return;
    window.__oyVisualBoardBound = true;

    document.addEventListener('mouseover', function (e) {
      const el = e.target && e.target.closest ? e.target.closest('[data-card-id]') : null;
      if (!el || !stateStore.state) return;
      const cid = el.getAttribute('data-card-id');
      const card = findCardInState(stateStore.state, cid);
      if (card && (!stateStore.hoverCard || stateStore.hoverCard.id !== card.id)) {
        stateStore.hoverCard = card;
        updateZoomOnly(card);
      }
    });

    document.addEventListener('click', function (e) {
      const target = e.target;
      if (!target || !target.closest) return;

      // Close modal or floating bar
      if (
        target.closest('button[data-close-modal]') ||
        (target.classList && target.classList.contains('oy-vp-modal-backdrop'))
      ) {
        stateStore.modal = null;
        renderAll();
        return;
      }
      if (target.closest('[data-close-bar]')) {
        stateStore.actionBar = null;
        renderAll();
        return;
      }

      // Inspector tab switch
      const tabBtn = target.closest('[data-tab]');
      if (tabBtn) {
        stateStore.inspectorTab = tabBtn.getAttribute('data-tab');
        renderAll();
        return;
      }

      // Action buttons
      const actBtn = target.closest('[data-act]');
      if (actBtn) {
        e.stopPropagation();
        const act = actBtn.getAttribute('data-act');
        if (act === 'move') {
          dispatchAction({
            action: 'move',
            instance_id: actBtn.getAttribute('data-card-id'),
            target_player: actBtn.getAttribute('data-player'),
            target_zone: actBtn.getAttribute('data-zone'),
            position: actBtn.getAttribute('data-position') || null,
            face_down: actBtn.getAttribute('data-fd') === '1' ? true : null,
            deck_position: actBtn.getAttribute('data-deck-pos') || 'top',
          });
          stateStore.actionBar = null;
        } else if (act === 'draw') {
          dispatchAction({ action: 'draw', player: actBtn.getAttribute('data-player'), count: 1 });
        } else if (act === 'shuffle') {
          dispatchAction({ action: 'shuffle', player: actBtn.getAttribute('data-player') });
        } else if (act === 'mill') {
          dispatchAction({ action: 'mill', player: actBtn.getAttribute('data-player'), count: parseInt(actBtn.getAttribute('data-count') || '1', 10) });
        } else if (act === 'excavate') {
          const pl = actBtn.getAttribute('data-player');
          dispatchAction({ action: 'excavate', player: pl, count: parseInt(actBtn.getAttribute('data-count') || '3', 10) });
          stateStore.modal = { player: pl, zone: 'MAIN_DECK', query: '' };
        } else if (act === 'spawn_token') {
          dispatchAction({ action: 'spawn_token', player: actBtn.getAttribute('data-player') });
        } else if (act === 'remove_token') {
          dispatchAction({ action: 'remove_token', instance_id: actBtn.getAttribute('data-card-id') });
          stateStore.actionBar = null;
        } else if (act === 'lp') {
          dispatchAction({ action: 'adjust_lp', player: actBtn.getAttribute('data-player'), delta: parseInt(actBtn.getAttribute('data-delta') || '0', 10), mode: 'delta' });
        } else if (act === 'lp_half') {
          dispatchAction({ action: 'adjust_lp', player: actBtn.getAttribute('data-player'), delta: 0, mode: 'halve' });
        } else if (act === 'set_phase') {
          dispatchAction({ action: 'set_phase', phase: actBtn.getAttribute('data-phase') });
        } else if (act === 'next_turn') {
          dispatchAction({ action: 'next_turn' });
        } else if (act === 'flip') {
          dispatchAction({ action: 'toggle_face_down', instance_id: actBtn.getAttribute('data-card-id') });
        } else if (act === 'set_pos') {
          dispatchAction({ action: 'set_position', instance_id: actBtn.getAttribute('data-card-id'), position: actBtn.getAttribute('data-position') });
        } else if (act === 'counter') {
          dispatchAction({ action: 'adjust_counters', instance_id: actBtn.getAttribute('data-card-id'), delta: parseInt(actBtn.getAttribute('data-delta') || '1', 10) });
        } else if (act === 'attach_xyz') {
          dispatchAction({ action: 'attach_material', source_id: actBtn.getAttribute('data-src-id'), target_xyz_id: actBtn.getAttribute('data-target-id') });
        } else if (act === 'detach_xyz') {
          dispatchAction({ action: 'detach_material', material_id: actBtn.getAttribute('data-mat-id'), target_zone: actBtn.getAttribute('data-zone') || 'GY' });
        } else if (act === 'flip_coin') {
          dispatchAction({ action: 'flip_coin' });
        } else if (act === 'roll_die') {
          dispatchAction({ action: 'roll_die' });
        } else if (act === 'undo') {
          dispatchAction({ action: 'undo' });
        } else if (act === 'redo') {
          dispatchAction({ action: 'redo' });
        } else if (act === 'clear_log') {
          dispatchAction({ action: 'clear_log' });
        }
        return;
      }

      // Pile click -> open Visual Card-Art Zone Browser Modal
      const pileEl = target.closest('[data-pile-player][data-pile-zone]');
      if (pileEl) {
        const pl = pileEl.getAttribute('data-pile-player');
        const zn = pileEl.getAttribute('data-pile-zone');
        stateStore.modal = { player: pl, zone: zn, query: '' };
        stateStore.actionBar = null;
        if (zn === 'MAIN_DECK') {
          dispatchAction({ action: 'mark_searched', player: pl });
        }
        renderAll();
        return;
      }

      // Card click -> select + open Floating Action Bar
      const cardEl = target.closest('.oy-vp-card[data-card-id]');
      if (cardEl && stateStore.state) {
        e.stopPropagation();
        const cid = cardEl.getAttribute('data-card-id');
        const rect = cardEl.getBoundingClientRect();
        stateStore.pinnedCardId = cid;
        stateStore.actionBar = { cardId: cid, x: rect.left + rect.width / 2, y: rect.bottom };
        dispatchAction({ action: 'select_card', instance_id: cid });
        renderAll();
        return;
      }

      // Click empty slot while a card is selected -> place card in that slot
      const slotEl = target.closest('.oy-vp-slot[data-drop-zone]');
      if (slotEl && stateStore.state && stateStore.state.selected_id && !slotEl.querySelector('.oy-vp-card')) {
        const tz = slotEl.getAttribute('data-drop-zone');
        const tp = slotEl.getAttribute('data-drop-player');
        const slotStr = slotEl.getAttribute('data-drop-slot');
        const slotIdx = slotStr !== null ? parseInt(slotStr, 10) : null;
        dispatchAction({
          action: 'move',
          instance_id: stateStore.state.selected_id,
          target_player: tp,
          target_zone: tz,
          target_slot: slotIdx,
        });
        stateStore.actionBar = null;
        return;
      }

      // Clicking elsewhere inside playmat dismisses floating bar
      if (stateStore.actionBar && !target.closest('.oy-vp-action-bar')) {
        stateStore.actionBar = null;
        renderAll();
      }
    });

    // Live modal search filter
    document.addEventListener('input', function (e) {
      if (e.target && e.target.id === 'oy-vp-modal-search-input' && stateStore.modal) {
        stateStore.modal.query = e.target.value || '';
        renderAll();
      }
    });

    // HTML5 Drag-and-Drop across Hand, Field Slots, Piles, and Zone Modal
    document.addEventListener('dragstart', function (e) {
      const cardEl = e.target && e.target.closest ? e.target.closest('[data-card-id]') : null;
      if (!cardEl) return;
      const cid = cardEl.getAttribute('data-card-id');
      stateStore.dragCardId = cid;
      stateStore.actionBar = null;
      if (e.dataTransfer) {
        e.dataTransfer.setData('text/plain', cid);
        e.dataTransfer.effectAllowed = 'move';
      }
    });

    document.addEventListener('dragover', function (e) {
      if (!stateStore.dragCardId) return;
      const dropEl = e.target && e.target.closest ? e.target.closest('[data-drop-zone]') : null;
      if (!dropEl) return;
      e.preventDefault();
      if (e.dataTransfer) e.dataTransfer.dropEffect = 'move';
      dropEl.classList.add('drag-over');
    });

    document.addEventListener('dragleave', function (e) {
      const dropEl = e.target && e.target.closest ? e.target.closest('[data-drop-zone]') : null;
      if (dropEl) dropEl.classList.remove('drag-over');
    });

    document.addEventListener('drop', function (e) {
      const dropEl = e.target && e.target.closest ? e.target.closest('[data-drop-zone]') : null;
      if (!dropEl) return;
      e.preventDefault();
      dropEl.classList.remove('drag-over');
      const cid = stateStore.dragCardId || (e.dataTransfer ? e.dataTransfer.getData('text/plain') : '');
      stateStore.dragCardId = null;
      if (!cid) return;

      const tz = dropEl.getAttribute('data-drop-zone');
      const tp = dropEl.getAttribute('data-drop-player');
      const slotStr = dropEl.getAttribute('data-drop-slot');
      const slotIdx = slotStr !== null ? parseInt(slotStr, 10) : null;
      stateStore.modal = null;
      dispatchAction({
        action: 'move',
        instance_id: cid,
        target_player: tp,
        target_zone: tz,
        target_slot: slotIdx,
      });
    });

    document.addEventListener('dragend', function () {
      stateStore.dragCardId = null;
      document.querySelectorAll('.drag-over').forEach(function (el) { el.classList.remove('drag-over'); });
    });

    // Escape closes modal & floating bar
    document.addEventListener('keydown', function (e) {
      if (e.key === 'Escape') {
        if (stateStore.modal || stateStore.actionBar) {
          stateStore.modal = null;
          stateStore.actionBar = null;
          renderAll();
        }
      }
    });
  }

  window.OpenYuGiPlaytest = {
    render: function (nextState) {
      bindEventsOnce();
      if (nextState && nextState.players) {
        for (const pid of ['p1', 'p2']) {
          const prev = stateStore.prevLp[pid];
          const curr = nextState.players[pid] ? nextState.players[pid].lp : null;
          if (prev !== null && curr !== null && curr !== prev) {
            stateStore.lpDelta[pid] = { val: curr - prev, ts: Date.now() };
          } else if (stateStore.lpDelta[pid] && (Date.now() - stateStore.lpDelta[pid].ts) > 1200) {
            stateStore.lpDelta[pid] = null;
          }
          stateStore.prevLp[pid] = curr;
        }
      }
      stateStore.state = nextState;
      renderAll();
    },
    toggleInspector: function (collapsed) {
      stateStore.inspectorCollapsed = !!collapsed;
      renderAll();
    },
    onImgError: function (imgEl) {
      const fb = imgEl.getAttribute('data-fb');
      if (fb && imgEl.getAttribute('data-tried-fb') !== '1') {
        imgEl.setAttribute('data-tried-fb', '1');
        imgEl.src = fb;
        return;
      }
      imgEl.style.display = 'none';
      const fallback = imgEl.nextElementSibling;
      if (fallback) fallback.style.display = 'block';
    },
    escapeHtml: escapeHtml,
  };
})();
</script>
"""
