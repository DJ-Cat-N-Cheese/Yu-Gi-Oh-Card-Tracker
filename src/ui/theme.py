from nicegui import ui

# Shared chart palette (purple-first, matches the editorial theme)
CHART_COLORS = [
    '#cba6f7', '#8a5ce8', '#89b4fa', '#4d6be8', '#f9e2af',
    '#6fcf7c', '#f38ba8', '#e8b34d', '#a79fc0', '#74c7ec',
]

METRIC_VALUE_CLASSES = {
    'primary': 'text-white',
    'secondary': 'oy-text-accent',
    'accent': 'oy-text-blue',
    'info': 'oy-text-blue',
    'positive': 'oy-text-green',
}

# Column ladder for cover-art tiles (storage boxes, set tiles) — the bigger
# siblings of the card grid in collection.py. Two columns on a phone keeps a
# tile ~155px wide at 390px, matching the card grids.
#
# The counts past `lg` look sparse for the viewport because the nav drawer takes
# 234px from every desktop width: at 1280px a tile still gets ~250px of content
# width, which is what the old `repeat(auto-fill, minmax(250px, 1fr))` produced.
TILE_GRID_COLUMNS = 'grid-cols-2 sm:grid-cols-3 xl:grid-cols-4 2xl:grid-cols-5'

GLOBAL_CSS = """
<style>
:root {
  --oy-bg: #0a0912;
  --oy-surface: rgba(255,255,255,.035);
  --oy-surface-solid: #13111f;
  --oy-surface-2: rgba(255,255,255,.06);
  --oy-border: rgba(255,255,255,.08);
  --oy-border-soft: rgba(255,255,255,.07);
  --oy-border-strong: rgba(255,255,255,.17);
  --oy-text: #f5f2fb;
  --oy-body-text: #c9c1de;
  --oy-muted: #9c95b2;
  --oy-faint: #8f88a6;
  --oy-soft: #a79fc0;
  --oy-placeholder: #4c465e;
  --oy-accent: #cba6f7;
  --oy-accent-deep: #8a5ce8;
  --oy-accent-bg: rgba(203,166,247,.14);
  --oy-accent-border: rgba(203,166,247,.38);
  --oy-blue: #89b4fa;
  --oy-green: #6fcf7c;
  --oy-green-bg: rgba(111,207,124,.14);
  --oy-red: #f38ba8;
  --oy-red-bg: rgba(243,139,168,.15);
  --oy-yellow: #f9e2af;
  --oy-gold: #e8b34d;
  --oy-ink: #14101d;
  --oy-font-display: ui-sans-serif, system-ui, -apple-system, BlinkMacSystemFont, "Segoe UI", sans-serif;
  --oy-font-body: ui-sans-serif, system-ui, -apple-system, BlinkMacSystemFont, "Segoe UI", sans-serif;
  --oy-font-mono: ui-monospace, "SFMono-Regular", Consolas, "Liberation Mono", monospace;
}

/* ---------- Base canvas ---------- */
body, body.body--dark {
  background: radial-gradient(1100px 560px at 88% -8%, #2a1d42 0%, #0a0912 55%) fixed var(--oy-bg) !important;
  font-family: var(--oy-font-body);
  color: var(--oy-body-text);
}
.q-layout, .q-page-container, .q-page { background: transparent !important; }

a { color: var(--oy-accent); }
a:hover { color: #e6d9fb; }

/* ---------- Accessibility: focus-visible & reduced motion (WCAG 2.2 AA) ---------- */
:focus-visible {
  outline: 2px solid var(--oy-accent);
  outline-offset: 2px;
}

@media (prefers-reduced-motion: reduce) {
  *, *::before, *::after {
    animation-duration: .01ms !important;
    animation-iteration-count: 1 !important;
    transition-duration: .01ms !important;
    scroll-behavior: auto !important;
  }
}

/* ---------- Keycaps & accent button keycap contrast ---------- */
.kbd, .oy-kbd {
  display: inline-flex;
  align-items: center;
  justify-content: center;
  padding: 1px 6px;
  border-radius: 5px;
  font-family: var(--oy-font-mono);
  font-size: 11px;
  font-weight: 600;
  line-height: 1.3;
  background: rgba(255,255,255,.08);
  color: var(--oy-text);
  border: 1px solid var(--oy-border-strong);
}
.btn-accent {
  background: var(--oy-accent) !important;
  border-color: var(--oy-accent) !important;
  color: var(--oy-ink) !important;
}
.btn-accent .kbd,
.btn-accent .oy-kbd,
.btn-accent .badge,
.q-btn.bg-secondary .kbd,
.q-btn.bg-secondary .oy-kbd {
  background: rgba(20, 16, 29, .18);
  color: var(--oy-ink);
  border-color: rgba(20, 16, 29, .28);
}

/* ---------- Deck Builder accessible tiles, ratio bar, empty states ---------- */
.oy-deck-tile {
  position: relative;
  border-radius: 9px;
  overflow: hidden;
  border: 1px solid var(--oy-border-strong);
  background: var(--oy-surface-2);
  display: flex;
  flex-direction: column;
}
.oy-deck-tile-missing {
  border: 2px dashed var(--oy-red) !important;
}
.oy-deck-tile-missing .oy-deck-tile-art {
  opacity: .66;
  filter: saturate(.45);
}
.oy-deck-tile-miss-badge {
  position: absolute;
  bottom: 4px;
  left: 4px;
  z-index: 10;
  background: #bf224b;
  color: #ffffff;
  font-size: 10px;
  font-weight: 800;
  padding: 1px 6px;
  border-radius: 5px;
  line-height: 1.3;
  pointer-events: none;
}
.oy-deck-tile-actions {
  display: grid;
  grid-template-columns: repeat(3, minmax(0, 1fr));
  border-top: 1px solid var(--oy-border);
  background: var(--oy-surface-solid);
}
.oy-tile-act-btn {
  min-height: 26px !important;
  min-width: 0 !important;
  padding: 0 2px !important;
  border-radius: 0 !important;
  font-size: 11px !important;
  font-weight: 700 !important;
  color: var(--oy-text) !important;
}
.oy-tile-act-btn:hover {
  background: var(--oy-accent-bg) !important;
  color: var(--oy-accent) !important;
}
.oy-ratio-bar {
  display: flex;
  height: 8px;
  width: 100%;
  border-radius: 999px;
  overflow: hidden;
  background: rgba(255,255,255,.09);
}
.oy-empty-state {
  display: flex;
  flex-direction: column;
  align-items: center;
  justify-content: center;
  text-align: center;
  padding: 36px 20px;
  gap: 8px;
  border: 1px dashed var(--oy-border-strong);
  border-radius: 14px;
  background: var(--oy-surface);
}

::-webkit-scrollbar { width: 10px; height: 10px; }
::-webkit-scrollbar-track { background: transparent; }
::-webkit-scrollbar-thumb {
  background: rgba(255,255,255,.14);
  border-radius: 999px;
  border: 2px solid transparent;
  background-clip: content-box;
}
::-webkit-scrollbar-thumb:hover { background-color: rgba(255,255,255,.25); }

/* ---------- Typography ---------- */
.text-h3, .text-h4, .text-h5 {
  font-family: var(--oy-font-display);
  font-weight: 700;
  color: var(--oy-text);
  letter-spacing: -.3px;
}
.text-h4 { font-size: 2.1rem; line-height: 1.1; }
.text-h5 { font-size: 1.6rem; line-height: 1.15; }
.text-h6 {
  font-family: var(--oy-font-display);
  font-weight: 600;
  color: var(--oy-text);
  letter-spacing: .2px;
}

.oy-h1 {
  font-family: var(--oy-font-display);
  font-size: 2.35rem;
  font-weight: 700;
  line-height: 1.05;
  letter-spacing: -.3px;
  color: var(--oy-text);
}
.oy-sub { font-size: 13px; color: var(--oy-muted); }
.oy-label {
  font-size: 10px;
  font-weight: 600;
  letter-spacing: 1.2px;
  text-transform: uppercase;
  color: var(--oy-muted);
}
.oy-stat {
  font-family: var(--oy-font-display);
  font-size: 2.1rem;
  font-weight: 700;
  line-height: 1.1;
  color: var(--oy-text);
}
.oy-mono { font-family: var(--oy-font-mono); }
.oy-display { font-family: var(--oy-font-display); letter-spacing: -.2px; }
.oy-seclabel {
  font-size: 11px;
  font-weight: 600;
  letter-spacing: 1.2px;
  text-transform: uppercase;
  color: var(--oy-blue);
}

/* ---------- Surfaces ---------- */
.q-card, .q-card--dark {
  background: var(--oy-surface);
  border: 1px solid var(--oy-border);
  border-radius: 14px;
  box-shadow: none;
  color: var(--oy-body-text);
}
.oy-card {
  background: var(--oy-surface);
  border: 1px solid var(--oy-border);
  border-radius: 14px;
}
.collection-card { overflow: hidden; border-radius: 10px; }

/* Legacy utility remaps: old pages use gray-* utilities everywhere */
.bg-dark { background: var(--oy-surface) !important; }
.bg-gray-900, .bg-gray-950 { background: rgba(255,255,255,.03) !important; }
.bg-gray-800 { background: rgba(255,255,255,.06) !important; }
.bg-gray-700 { background: rgba(255,255,255,.09) !important; }
.border-gray-600, .border-gray-700, .border-gray-800 { border-color: var(--oy-border) !important; }
.hover\\:bg-gray-800:hover, .hover\\:bg-gray-700:hover { background: rgba(255,255,255,.05) !important; }
.hover\\:border-gray-500:hover, .hover\\:border-gray-600:hover { border-color: rgba(203,166,247,.45) !important; }
.text-gray-300 { color: var(--oy-body-text) !important; }
.text-gray-400, .text-gray-600, .text-grey-4, .text-grey-5 { color: var(--oy-muted) !important; }
.text-gray-500, .text-grey-6 { color: var(--oy-faint) !important; }

/* Semantic accent remaps: set codes gold, prices green, warnings soft */
.text-yellow-500, .text-orange-400 { color: var(--oy-gold) !important; }
.text-yellow-400 { color: var(--oy-yellow) !important; }
.text-green-400, .text-green-500 { color: var(--oy-green) !important; }
.text-red-400, .text-red-500 { color: var(--oy-red) !important; }
.text-blue-300, .text-blue-400 { color: var(--oy-blue) !important; }
.text-purple-400 { color: var(--oy-accent) !important; }
.font-mono { font-family: var(--oy-font-mono) !important; }

/* Semantic utility classes for Python-rendered elements */
.oy-text-accent { color: var(--oy-accent) !important; }
.oy-text-blue { color: var(--oy-blue) !important; }
.oy-text-green { color: var(--oy-green) !important; }
.oy-text-gold { color: var(--oy-gold) !important; }
.oy-text-body { color: var(--oy-body-text) !important; }
.oy-text-muted { color: var(--oy-muted) !important; }
.oy-text-faint { color: var(--oy-faint) !important; }
.oy-text-soft { color: var(--oy-soft) !important; }
.oy-text-placeholder { color: var(--oy-placeholder) !important; }
.oy-interactive-muted { color: var(--oy-muted) !important; }
.oy-interactive-muted:hover { color: var(--oy-text) !important; }
.oy-accent-border-hover:hover { border-color: rgba(203,166,247,.45) !important; }
.oy-metric-card:hover { border-color: rgba(203,166,247,.4) !important; }
.oy-nav-card:hover { border-color: rgba(203,166,247,.45) !important; }
.oy-nav-glow { background: rgba(203,166,247,.1); }
.oy-nav-card:hover .oy-nav-glow { background: rgba(203,166,247,.2); }
.oy-nav-card:hover .oy-nav-card-title { color: var(--oy-accent) !important; }
.oy-add-storage:hover { border-color: rgba(203,166,247,.6) !important; }
.oy-add-storage:hover .oy-add-storage-icon { color: var(--oy-accent) !important; }
.oy-add-storage:hover .oy-add-storage-label { color: var(--oy-text) !important; }

.q-separator { background: rgba(255,255,255,.08) !important; }

/* ---------- Buttons ---------- */
.q-btn {
  font-family: var(--oy-font-body);
  font-weight: 600;
  letter-spacing: .2px;
  text-transform: none;
}
.q-btn--rectangle { border-radius: 999px; }
.q-btn.bg-secondary, .q-btn.bg-accent,
.q-btn.bg-positive, .q-btn.bg-negative, .q-btn.bg-info, .q-btn.bg-warning,
.q-btn.bg-secondary .q-btn__content, .q-btn.bg-secondary .q-icon {
  color: var(--oy-ink) !important;
}
.q-btn.bg-primary { color: var(--oy-text) !important; }
.q-btn.bg-green { background: var(--oy-green) !important; color: var(--oy-ink) !important; }
.q-btn.bg-red { background: var(--oy-red) !important; color: var(--oy-ink) !important; }
.q-btn.bg-orange { background: var(--oy-gold) !important; color: var(--oy-ink) !important; }

.q-btn.bg-purple { background: var(--oy-accent-deep) !important; color: #fff !important; }
.q-btn.bg-blue { background: var(--oy-blue) !important; color: var(--oy-ink) !important; }

/* ---------- Uploader (drop zones) ---------- */
.q-uploader {
  background: rgba(255,255,255,.03);
  border: 1px dashed rgba(255,255,255,.18);
  border-radius: 12px;
  box-shadow: none;
}
.q-uploader__header {
  background: transparent;
  color: var(--oy-body-text);
}
.q-uploader__list { background: transparent; }

/* Chips on light accent backgrounds need dark ink text */
.q-chip.bg-secondary, .q-chip.bg-accent,
.q-chip.bg-positive, .q-chip.bg-warning {
  color: var(--oy-ink) !important;
}
.q-chip.bg-primary { color: var(--oy-text) !important; }
.q-chip.bg-primary .q-icon { color: var(--oy-text) !important; }
.q-chip.bg-secondary .q-icon,
.q-chip.bg-accent .q-icon, .q-chip.bg-positive .q-icon, .q-chip.bg-warning .q-icon {
  color: var(--oy-ink) !important;
}

/* ---------- Fields ---------- */
.q-field__control {
  background: rgba(255,255,255,.04);
  border-radius: 10px;
  box-shadow: inset 0 0 0 1px var(--oy-border);
  padding: 0 12px;
}
.q-field--standard .q-field__control:before,
.q-field--standard .q-field__control:after { display: none; }
.q-field--outlined .q-field__control:before,
.q-field--outlined .q-field__control:after { border: none; }
.q-field--focused .q-field__control { box-shadow: inset 0 0 0 1px rgba(203,166,247,.6); }
.q-field__native, .q-field__input, .q-field__prefix, .q-field__suffix {
  color: var(--oy-text) !important;
  font-family: var(--oy-font-body);
}
.q-field__label { color: var(--oy-muted); }
.q-field__marginal { color: var(--oy-muted); }

/* ---------- Tables ---------- */
.q-table__container {
  background: var(--oy-surface) !important;
  border: 1px solid var(--oy-border);
  border-radius: 12px;
}
.q-table thead th {
  font-size: 10.5px;
  font-weight: 600;
  letter-spacing: .8px;
  text-transform: uppercase;
  color: var(--oy-faint);
}
.q-table tbody td { color: var(--oy-body-text); }
.q-table tbody tr:hover { background: rgba(255,255,255,.03); }
.q-table__bottom { color: var(--oy-muted); }

/* ---------- Tabs ---------- */
.q-tab {
  text-transform: none;
  font-family: var(--oy-font-body);
  font-weight: 600;
  letter-spacing: .2px;
  color: var(--oy-muted);
}
.q-tab--active { color: var(--oy-accent); }
.q-tab__indicator { background: var(--oy-accent); }

/* ---------- Overlays ---------- */
.q-dialog .q-card, .q-menu {
  background: #171321;
  border: 1px solid rgba(255,255,255,.1);
  backdrop-filter: blur(12px);
}
.q-menu { border-radius: 12px; color: var(--oy-body-text); }
.q-item__label { color: var(--oy-body-text); }
.q-item--active, .q-manual-focusable--focused { color: var(--oy-accent); }
.q-tooltip {
  background: #241c3a;
  color: #ecdffb;
  border-radius: 8px;
  font-family: var(--oy-font-body);
}
.q-notification { border-radius: 12px; font-family: var(--oy-font-body); }

/* ---------- Single-card views ---------- */
.oy-single-card-dialog,
.q-dialog .q-card.oy-single-card-dialog {
  background:
    radial-gradient(900px 520px at 5% 8%, rgba(138,92,232,.16), transparent 62%),
    linear-gradient(135deg, #0d0b17 0%, #12101d 48%, #0a0912 100%);
  border: 0;
  border-radius: 0;
  color: var(--oy-body-text);
}
.oy-single-card-shell { background: transparent; }
.oy-single-card-art {
  background:
    radial-gradient(circle at 50% 42%, rgba(203,166,247,.13), transparent 42%),
    linear-gradient(155deg, rgba(255,255,255,.035), rgba(0,0,0,.2));
  border-right: 1px solid var(--oy-border);
  overflow: hidden;
}
.oy-single-card-art::after {
  content: '';
  position: absolute;
  inset: 9%;
  border: 1px solid rgba(203,166,247,.08);
  border-radius: 24px;
  pointer-events: none;
}
.oy-single-card-image {
  z-index: 1;
  border-radius: 10px;
  filter: drop-shadow(0 24px 38px rgba(0,0,0,.52));
}
.oy-single-card-content { background: transparent; }
.q-btn.oy-single-card-close {
  background: rgba(10,9,18,.72) !important;
  border: 1px solid rgba(255,255,255,.12);
  color: var(--oy-soft) !important;
  backdrop-filter: blur(10px);
  transition: background .15s, border-color .15s, color .15s;
}
.q-btn.oy-single-card-close:hover {
  background: rgba(203,166,247,.14) !important;
  border-color: rgba(203,166,247,.42);
  color: var(--oy-text) !important;
}
.q-btn.oy-single-card-close .q-btn__content {
  color: var(--oy-text) !important;
  font-family: var(--oy-font-body);
  font-size: 30px;
  font-weight: 400;
  line-height: 1;
}
.oy-single-card-title {
  font-family: var(--oy-font-display);
  color: var(--oy-text);
  font-weight: 700;
  line-height: 1.08;
  letter-spacing: -.45px;
}
.oy-single-card-meta {
  font-family: var(--oy-font-mono);
  color: var(--oy-faint);
  font-size: 11px;
}
.oy-single-card-panel,
.q-card.oy-single-card-panel {
  background: rgba(255,255,255,.032);
  border: 1px solid var(--oy-border);
  border-radius: 14px;
  box-shadow: none;
}
.oy-single-card-stat {
  min-width: 0;
  padding: 13px 14px;
  gap: 4px;
  background: rgba(255,255,255,.028);
  border: 1px solid rgba(255,255,255,.065);
  border-radius: 11px;
}
.oy-single-card-stat-label {
  color: var(--oy-muted);
  font-size: 10px;
  font-weight: 600;
  letter-spacing: 1.1px;
  line-height: 1.2;
  text-transform: uppercase;
}
.oy-single-card-stat-value {
  color: var(--oy-text);
  font-family: var(--oy-font-display);
  font-size: 17px;
  font-weight: 600;
  line-height: 1.25;
  overflow-wrap: anywhere;
}
.oy-single-card-effect {
  color: var(--oy-body-text);
  font-size: 16px;
  line-height: 1.72;
}
.oy-single-card-status .q-chip {
  background: rgba(203,166,247,.11) !important;
  border: 1px solid rgba(203,166,247,.2);
  color: #e8def7 !important;
}
.oy-single-card-status .q-chip .q-icon { color: var(--oy-accent) !important; }
.oy-single-card-owned {
  color: var(--oy-accent);
  font-family: var(--oy-font-display);
  font-weight: 700;
}
.oy-single-card-owned-locations {
  color: var(--oy-muted);
  font-size: 12px;
  line-height: 1.35;
  overflow-wrap: anywhere;
}

/* Storage breakdown: hover shows a tooltip, tap opens the menu. On touch devices
   the tooltip is suppressed so a tap does not fire both at once. */
.oy-storage-chip .oy-storage-chip-caret {
  color: var(--oy-accent) !important;
  opacity: .75;
}
.oy-storage-menu {
  background: var(--oy-surface);
  border: 1px solid var(--oy-border);
  border-radius: 12px;
  color: var(--oy-body-text);
}
@media (hover: none) {
  .oy-storage-tip { display: none !important; }
}
@media (hover: hover) and (pointer: fine) {
  .oy-storage-chip .oy-storage-chip-caret { opacity: .45; }
  .oy-storage-chip:hover .oy-storage-chip-caret { opacity: 1; }
}
.oy-single-card-inventory,
.q-card.oy-single-card-inventory { background: rgba(203,166,247,.035); }
.oy-single-card-set-list { overflow: hidden; }
.oy-single-card-set-header {
  background: rgba(203,166,247,.07);
  border-bottom: 1px solid var(--oy-border);
  color: var(--oy-muted);
  font-size: 10px;
  font-weight: 600;
  letter-spacing: 1px;
  text-transform: uppercase;
}
.oy-single-card-set-row {
  border-bottom: 1px solid rgba(255,255,255,.055);
  color: var(--oy-body-text);
}
.oy-single-card-set-row:last-child { border-bottom: 0; }
.oy-single-card-set-row:hover { background: rgba(255,255,255,.025); }
.oy-single-card-chart {
  background: rgba(255,255,255,.02);
  border: 1px solid var(--oy-border);
  border-radius: 12px;
  overflow: hidden;
}
.oy-single-card-table-header { background: rgba(203,166,247,.07); }
.oy-single-card-table-row {
  border-bottom: 1px solid rgba(255,255,255,.055);
  transition: background .15s;
}
.oy-single-card-table-row:hover { background: rgba(203,166,247,.055); }

@media (max-width: 639px) {
  /* Collection controls: keep fields and view toggles usable at phone widths. */
  .oy-collection-title-row {
    align-items: flex-start !important;
    flex-wrap: wrap !important;
    gap: 16px;
  }
  .oy-collection-view-toggle {
    display: flex !important;
    width: 100%;
  }
  .oy-collection-view-toggle > .q-btn {
    flex: 1 1 50%;
    min-height: 44px;
    min-width: 0;
  }
  .oy-collection-controls {
    align-items: stretch !important;
    gap: 12px !important;
  }
  .oy-collection-controls > .q-field {
    flex: 1 1 100%;
    width: 100% !important;
    min-width: 0 !important;
  }
  .oy-collection-controls > .nicegui-row {
    max-width: 100%;
    flex-wrap: wrap;
  }
  .oy-collection-controls > .nicegui-row .q-field {
    flex: 1 1 180px;
    min-width: 0;
  }
  .oy-collection-controls > .q-space { display: none; }
  .oy-collection-pagination {
    flex-wrap: wrap;
    gap: 8px;
    padding-inline: 4px !important;
  }

  /* Use a normal block stack so dynamically injected responsive utilities
     cannot leave the details one viewport to the right of the artwork. */
  .oy-single-card-shell {
    display: block !important;
    height: 100% !important;
    min-height: 0 !important;
    overflow-x: hidden !important;
    overflow-y: auto !important;
  }
  .oy-single-card-art {
    border-right: 0;
    border-bottom: 1px solid var(--oy-border);
    height: 48dvh !important;
    min-height: 280px;
    max-height: 430px;
    padding: 20px 44px 20px 20px !important;
  }
  .oy-single-card-art::after { inset: 6%; }
  .oy-single-card-image {
    width: auto !important;
    height: 100% !important;
    max-width: 100% !important;
    max-height: 100% !important;
    aspect-ratio: 59 / 86;
  }
  .oy-single-card-image .q-img__container,
  .oy-single-card-image .q-img__image {
    width: 100% !important;
    height: 100% !important;
  }
  .oy-single-card-image .q-img__image { object-fit: contain !important; }
  .oy-single-card-content {
    width: 100% !important;
    height: auto !important;
    overflow-y: visible !important;
  }
  .q-btn.oy-single-card-close {
    position: fixed !important;
    top: max(12px, env(safe-area-inset-top)) !important;
    right: max(12px, env(safe-area-inset-right)) !important;
    width: 48px;
    height: 48px;
    min-width: 48px;
    min-height: 48px;
    background: var(--oy-ink) !important;
    border-color: rgba(203,166,247,.65);
    color: var(--oy-text) !important;
    box-shadow: 0 6px 22px rgba(0,0,0,.55);
    z-index: 10000 !important;
  }
  .q-btn.oy-single-card-close .q-btn__content { font-size: 32px; }
}

@media (max-width: 767px) {
  /* Deck builder: stack the library above the deck and constrain every child. */
  .oy-deck-builder-header {
    align-items: stretch !important;
    flex-wrap: wrap !important;
    gap: 10px !important;
  }
  .oy-deck-builder-header > .nicegui-column { flex: 1 0 100%; }
  .oy-deck-builder-header > .q-field {
    flex: 1 1 230px;
    width: auto;
    min-width: 0 !important;
  }
  .oy-deck-builder-header > .q-space { display: none; }
  .oy-deck-builder-header .q-btn,
  .deck-builder-library-controls .q-btn,
  .deck-builder-deck-area .q-btn,
  .oy-tile-act-btn,
  .oy-quick-add-btn,
  .oy-subnav-btn,
  .oy-navrow {
    min-width: 44px;
    min-height: 44px;
  }
  #deck-builder-container {
    display: flex !important;
    flex-direction: column !important;
    align-items: stretch !important;
    width: 100%;
    min-width: 0;
    overflow: hidden;
  }
  .deck-builder-search-results {
    position: relative !important;
    top: auto !important;
    width: 100% !important;
    height: min(58dvh, 520px) !important;
    min-height: 400px;
    flex: none !important;
  }
  .deck-builder-library-header {
    align-items: stretch !important;
    flex-wrap: wrap !important;
    gap: 8px;
  }
  .deck-builder-library-header > .oy-display { width: 100%; }
  .deck-builder-library-controls {
    width: 100%;
    flex-wrap: wrap !important;
  }
  .deck-builder-library-controls .q-field {
    flex: 1 1 96px;
    width: auto !important;
    min-width: 0;
  }
  .deck-builder-library-controls .q-separator { display: none; }
  #gallery-list {
    grid-template-columns: repeat(auto-fill, minmax(108px, 1fr)) !important;
  }
  .deck-builder-deck-area {
    width: 100%;
    min-width: 0;
    flex: none !important;
  }
  .deck-builder-deck-area > .oy-card { padding: 10px !important; }
  #deck-main, #deck-extra, #deck-side {
    grid-template-columns: repeat(auto-fill, minmax(136px, 1fr)) !important;
    gap: 8px !important;
  }
  .q-dialog__inner--right > .q-card {
    width: min(100vw, 384px) !important;
    max-width: 100vw;
  }
}

/* ---------- Shell (drawer + header) ---------- */
.q-drawer {
  background: rgba(15,13,24,.85);
  border-right: 1px solid var(--oy-border-soft);
  backdrop-filter: blur(12px);
}
.q-header {
  background: rgba(10,9,18,.75);
  border-bottom: 1px solid var(--oy-border-soft);
  backdrop-filter: blur(12px);
}

.oy-logo {
  font-family: var(--oy-font-display);
  font-size: 19px;
  font-weight: 600;
  letter-spacing: .3px;
  color: #f4f1fa;
}
.oy-navlabel {
  font-size: 10px;
  font-weight: 600;
  letter-spacing: 1.6px;
  color: var(--oy-faint);
  padding: 0 12px;
}
.oy-navrow {
  display: flex;
  align-items: center;
  gap: 10px;
  padding: 9px 12px;
  border-radius: 8px;
  font-size: 13px;
  font-weight: 500;
  color: var(--oy-muted);
  cursor: pointer;
  transition: background .15s, color .15s;
}
.oy-navrow:hover { color: #ecdffb; background: rgba(255,255,255,.04); }
.oy-navrow.active {
  background: linear-gradient(90deg, rgba(203,166,247,.16), rgba(203,166,247,.02));
  color: #ecdffb;
}
.oy-dot {
  width: 5px;
  height: 5px;
  border-radius: 50%;
  background: var(--oy-accent);
  box-shadow: 0 0 8px var(--oy-accent);
  flex: none;
}

/* ---------- Playtest Board (Item #11 / #548) ---------- */
.oy-pt-workspace {
  display: grid;
  grid-template-columns: minmax(0, 1fr) 340px;
  gap: 16px;
  align-items: start;
  width: 100%;
  min-width: 0;
}
.oy-pt-workspace.oy-pt-sidebar-collapsed {
  grid-template-columns: minmax(0, 1fr);
}
.oy-pt-playmat {
  background: #100d1b;
  border: 1px solid var(--oy-border-strong);
  border-radius: 16px;
  padding: 12px;
  display: flex;
  flex-direction: column;
  gap: 10px;
  min-width: 0;
  max-width: 100%;
}
.oy-pt-hand-bar {
  background: var(--oy-surface-solid);
  border: 1px solid var(--oy-border);
  border-radius: 12px;
  padding: 8px 10px;
  display: flex;
  flex-direction: column;
  gap: 6px;
  min-width: 0;
  max-width: 100%;
}
.oy-pt-hand-scroll {
  display: flex;
  flex-wrap: nowrap;
  gap: 8px;
  overflow-x: auto;
  padding: 4px 2px 6px;
  scrollbar-width: thin;
}
.oy-pt-grid-scroll {
  width: 100%;
  min-width: 0;
  max-width: 100%;
  overflow-x: auto;
  padding-top: 8px;
  padding-bottom: 4px;
}
.oy-pt-grid-inner {
  display: flex;
  flex-direction: column;
  gap: 8px;
  min-width: 690px;
}
.oy-pt-zone-row {
  display: grid;
  grid-template-columns: repeat(7, minmax(0, 1fr));
  gap: 8px;
  align-items: stretch;
}
.oy-pt-slot {
  position: relative;
  width: 100%;
  min-height: 102px;
  border-radius: 10px;
  border: 1px dashed var(--oy-border-strong);
  background: rgba(255,255,255,.03);
  padding: 6px;
  display: flex;
  flex-direction: column;
  justify-content: space-between;
  align-items: center;
  text-align: center;
  transition: border-color .14s, background .14s;
}
.oy-pt-slot.has-pend {
  padding-top: 14px;
}
.oy-pt-slot:hover {
  border-color: var(--oy-accent-border);
  background: rgba(203,166,247,.08);
}
.oy-pt-slot-target {
  border: 2px solid var(--oy-green) !important;
  background: var(--oy-green-bg) !important;
  cursor: pointer;
}
.oy-pt-slot-emz {
  border-style: solid;
  border-color: var(--oy-accent-border);
  background: var(--oy-accent-bg);
}
.oy-pt-slot-pile {
  border-style: solid;
  background: var(--oy-surface-solid);
  cursor: pointer;
}
.oy-pt-slot-pile-empty {
  border-style: dashed;
  border-color: var(--oy-red);
  background: var(--oy-red-bg);
}
.oy-pt-zone-label {
  font-size: 10px;
  font-weight: 700;
  text-transform: uppercase;
  letter-spacing: .04em;
  color: var(--oy-faint);
  line-height: 1.1;
}
.oy-pt-slot-emz .oy-pt-zone-label,
.oy-pt-slot-pile-empty .oy-pt-zone-label {
  color: var(--oy-text);
}
.oy-pt-pend-badge {
  position: absolute;
  top: -8px;
  z-index: 5;
  pointer-events: none;
  font-family: var(--oy-font-mono);
  font-size: 9.5px;
  font-weight: 800;
  padding: 1px 5px;
  border-radius: 4px;
  background: var(--oy-surface-solid);
  color: var(--oy-blue);
  border: 1px solid var(--oy-blue);
}
.oy-pt-pend-left { left: 4px; }
.oy-pt-pend-right { right: 4px; }

.oy-pt-card {
  position: relative;
  width: 100%;
  min-height: 86px;
  border-radius: 8px;
  background: #1c182c;
  border: 1.5px solid var(--oy-border-strong);
  border-top: 4px solid #d99b52;
  padding: 5px 6px;
  display: flex;
  flex-direction: column;
  justify-content: space-between;
  text-align: left;
  color: var(--oy-text);
  cursor: pointer;
  transition: transform .15s, box-shadow .15s, border-color .15s;
}
.oy-pt-card:hover {
  border-color: var(--oy-accent);
  transform: translateY(-1px);
}
.oy-pt-card.selected {
  border-color: var(--oy-accent);
  box-shadow: 0 0 0 2px var(--oy-accent);
}
.oy-pt-card.type-spell { border-top-color: #4eb89a; }
.oy-pt-card.type-trap { border-top-color: #d975a8; }
.oy-pt-card.type-xyz { border-top-color: #a3a3c2; }
.oy-pt-card.type-fusion { border-top-color: #b884e6; }
.oy-pt-card.type-synchro { border-top-color: #e6e2f5; }
.oy-pt-card.type-link { border-top-color: #6ea3f0; }
.oy-pt-card.type-token { border-top-color: #99a3b8; border-style: dashed; }
.oy-pt-card.pos-def {
  transform: rotate(-90deg) scale(0.84);
  margin: 0 auto;
  width: 78px;
  min-height: 84px;
}
.oy-pt-card.pos-def:hover {
  transform: rotate(-90deg) scale(0.87);
}
.oy-pt-card.face-down {
  background: #291c3d;
  border-color: var(--oy-accent-border);
  border-top-color: var(--oy-accent);
  color: #f5f2fb;
  align-items: center;
  justify-content: center;
  text-align: center;
}
.oy-pt-card.has-xyz {
  box-shadow: 0 3px 0 0 rgba(255,255,255,.12), 0 6px 0 0 var(--oy-accent-border);
}
.oy-pt-card.has-xyz.selected {
  box-shadow: 0 0 0 2px var(--oy-accent), 0 4px 0 0 rgba(255,255,255,.12), 0 7px 0 0 var(--oy-accent-border);
}
.oy-pt-hand-card {
  flex: 0 0 116px;
  min-height: 86px;
}
.oy-pt-card-name {
  font-size: 11px;
  font-weight: 700;
  line-height: 1.2;
  color: var(--oy-text);
  display: -webkit-box;
  -webkit-line-clamp: 2;
  -webkit-box-orient: vertical;
  overflow: hidden;
  word-break: break-word;
}
.oy-pt-mini-tag {
  font-family: var(--oy-font-mono);
  font-size: 9.5px;
  font-weight: 800;
  padding: 1px 4px;
  border-radius: 4px;
  background: rgba(255,255,255,.08);
  color: var(--oy-text);
  border: 1px solid var(--oy-border);
}
.oy-pt-mini-tag.xyz { background: var(--oy-accent-bg); color: var(--oy-accent); border-color: var(--oy-accent-border); }
.oy-pt-mini-tag.ctr { background: rgba(249,226,175,.14); color: var(--oy-yellow); border-color: var(--oy-yellow); }
.oy-pt-mini-tag.pos { background: rgba(137,180,250,.14); color: var(--oy-blue); border-color: var(--oy-blue); }
.oy-pt-mini-tag.tok { background: var(--oy-green-bg); color: var(--oy-green); border-color: var(--oy-green); }
.oy-pt-lp-block {
  background: var(--oy-surface-solid);
  border: 1px solid var(--oy-border);
  border-radius: 10px;
  padding: 8px 10px;
}
.oy-pt-lp-block.active-turn {
  border-color: var(--oy-accent);
  box-shadow: 0 0 0 1px var(--oy-accent-border);
}
@media (max-width: 1180px) {
  .oy-pt-workspace {
    grid-template-columns: minmax(0, 1fr);
  }
}

/* ---------- Deck Manager / Library UI (Item #15 / #563) ---------- */
.oy-decks-topbar {
  display: flex;
  align-items: center;
  justify-content: space-between;
  flex-wrap: wrap;
  gap: 10px;
  padding: 10px 14px;
  background: var(--oy-surface);
  border: 1px solid var(--oy-border);
  border-radius: 14px;
  width: 100%;
  min-width: 0;
}
.oy-seg-group {
  display: inline-flex;
  align-items: center;
  gap: 4px;
  padding: 3px;
  border-radius: 999px;
  background: rgba(255,255,255,.04);
  border: 1px solid var(--oy-border);
}
.oy-seg-btn {
  border-radius: 999px !important;
  min-height: 32px !important;
  padding: 0 14px !important;
  font-size: 13px !important;
  font-weight: 600 !important;
  color: var(--oy-body-text) !important;
}
.oy-seg-btn .q-btn__content,
.oy-seg-btn .q-icon {
  color: var(--oy-body-text) !important;
}
.oy-seg-btn:hover,
.oy-seg-btn:hover .q-btn__content,
.oy-seg-btn:hover .q-icon {
  color: var(--oy-text) !important;
}
.oy-seg-btn.oy-seg-active {
  background: var(--oy-accent) !important;
  color: var(--oy-ink) !important;
}
.oy-seg-btn.oy-seg-active .q-btn__content,
.oy-seg-btn.oy-seg-active .q-icon {
  color: var(--oy-ink) !important;
}
.oy-dl-workspace {
  display: grid;
  grid-template-columns: 260px minmax(0, 1fr);
  gap: 16px;
  align-items: start;
  width: 100%;
  min-width: 0;
}
.oy-dl-workspace.oy-dl-sidebar-collapsed {
  grid-template-columns: minmax(0, 1fr);
}
.oy-dl-sidebar {
  background: var(--oy-surface);
  border: 1px solid var(--oy-border);
  border-radius: 14px;
  padding: 12px;
  display: flex;
  flex-direction: column;
  gap: 6px;
  position: sticky;
  top: 16px;
  max-height: calc(100vh - 140px);
  overflow-y: auto;
  min-width: 0;
}
.oy-dl-folder-row {
  display: flex;
  align-items: center;
  gap: 6px;
  width: 100%;
  min-width: 0;
  padding: 6px 8px;
  border-radius: 9px;
  color: var(--oy-body-text);
  cursor: pointer;
  transition: background .14s, color .14s, border-color .14s;
  border: 1px solid transparent;
}
.oy-dl-folder-row:hover {
  background: rgba(255,255,255,.05);
  color: var(--oy-text);
}
.oy-dl-folder-row.oy-dl-folder-active {
  background: var(--oy-accent-bg);
  border-color: var(--oy-accent-border);
  color: var(--oy-text);
}
.oy-dl-folder-dot {
  width: 9px;
  height: 9px;
  border-radius: 50%;
  flex: none;
  box-shadow: 0 0 6px rgba(203,166,247,.35);
}
.oy-dl-count-badge {
  font-family: var(--oy-font-mono);
  font-size: 11px;
  font-weight: 700;
  padding: 1px 7px;
  border-radius: 999px;
  background: rgba(255,255,255,.07);
  color: var(--oy-body-text);
  flex: none;
}
.oy-dl-folder-active .oy-dl-count-badge {
  background: rgba(203,166,247,.25);
  color: var(--oy-text);
}
.oy-dl-toolbar {
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: 10px;
  padding: 10px 14px;
  background: var(--oy-surface);
  border: 1px solid var(--oy-border);
  border-radius: 14px;
  width: 100%;
  min-width: 0;
}
.oy-dl-bulk-bar {
  display: flex;
  align-items: center;
  justify-content: space-between;
  flex-wrap: wrap;
  gap: 10px;
  padding: 10px 14px;
  background: rgba(203,166,247,.12);
  border: 1px solid var(--oy-accent-border);
  border-radius: 12px;
  width: 100%;
  min-width: 0;
}
.oy-dl-grid {
  display: grid;
  grid-template-columns: repeat(auto-fill, minmax(252px, 1fr));
  gap: 14px;
  width: 100%;
  min-width: 0;
}
.oy-deck-lib-card {
  background: var(--oy-surface);
  border: 1px solid var(--oy-border);
  border-radius: 14px;
  overflow: hidden;
  display: flex;
  flex-direction: column;
  transition: transform .16s ease, border-color .16s ease, box-shadow .16s ease;
  min-width: 0;
}
.oy-deck-lib-card:hover {
  border-color: var(--oy-accent-border);
  transform: translateY(-2px);
  box-shadow: 0 10px 26px rgba(0,0,0,.35);
}
.oy-deck-lib-card.oy-deck-selected {
  border-color: var(--oy-accent);
  box-shadow: 0 0 0 2px var(--oy-accent-border);
}
.oy-deck-cover {
  position: relative;
  height: 118px;
  width: 100%;
  overflow: hidden;
  background: radial-gradient(circle at 80% 15%, rgba(203,166,247,.26), rgba(20,16,29,.95) 68%), #13111f;
  border-bottom: 1px solid var(--oy-border);
  cursor: pointer;
}
.oy-deck-cover-img {
  width: 100%;
  height: 100%;
  object-fit: cover;
  object-position: center 22%;
  opacity: .84;
  transition: transform .22s ease, opacity .18s ease;
}
.oy-deck-lib-card:hover .oy-deck-cover-img {
  transform: scale(1.04);
  opacity: .94;
}
.oy-deck-cover-scrim {
  position: absolute;
  inset: 0;
  background: linear-gradient(180deg, rgba(10,9,18,.52) 0%, rgba(10,9,18,.12) 45%, rgba(10,9,18,.84) 100%);
  pointer-events: none;
}
.oy-deck-folder-pill {
  display: inline-flex;
  align-items: center;
  gap: 6px;
  padding: 2px 8px;
  border-radius: 999px;
  background: rgba(10,9,18,.78);
  border: 1px solid rgba(255,255,255,.16);
  color: var(--oy-text);
  font-size: 11px;
  font-weight: 600;
  max-width: 100%;
  min-width: 0;
}
.oy-deck-mes-chip {
  font-family: var(--oy-font-mono);
  font-size: 11.5px;
  font-weight: 700;
  padding: 2px 8px;
  border-radius: 7px;
  background: rgba(255,255,255,.06);
  border: 1px solid var(--oy-border);
  color: var(--oy-text);
}
.oy-deck-tag-pill {
  font-size: 11px;
  font-weight: 600;
  padding: 1px 8px;
  border-radius: 999px;
  background: rgba(137,180,250,.14);
  border: 1px solid rgba(137,180,250,.32);
  color: #cfe0ff;
  cursor: pointer;
}
.oy-deck-tag-pill:hover {
  background: rgba(137,180,250,.24);
}
.oy-own-bar-track {
  width: 100%;
  height: 5px;
  border-radius: 999px;
  background: rgba(255,255,255,.1);
  overflow: hidden;
}
.oy-own-bar-fill {
  height: 100%;
  border-radius: 999px;
  transition: width .2s ease;
}
.oy-deck-lib-row {
  display: flex;
  align-items: center;
  gap: 10px;
  width: 100%;
  min-width: 0;
  padding: 8px 12px;
  border-radius: 12px;
  background: var(--oy-surface);
  border: 1px solid var(--oy-border);
  transition: border-color .14s, background .14s;
}
.oy-deck-lib-row:hover {
  border-color: var(--oy-accent-border);
  background: rgba(255,255,255,.05);
}
.oy-deck-lib-row.oy-deck-selected {
  border-color: var(--oy-accent);
  background: rgba(203,166,247,.08);
}
.oy-dl-swatch {
  width: 24px;
  height: 24px;
  border-radius: 50%;
  cursor: pointer;
  border: 2px solid transparent;
  transition: transform .12s, border-color .12s;
}
.oy-dl-swatch:hover { transform: scale(1.12); }
.oy-dl-swatch.oy-dl-swatch-active {
  border-color: #ffffff;
  box-shadow: 0 0 0 2px var(--oy-accent);
}
@media (max-width: 900px) {
  .oy-dl-workspace {
    grid-template-columns: minmax(0, 1fr);
  }
  .oy-dl-sidebar {
    position: relative;
    top: auto;
    max-height: none;
  }
}
@media (max-width: 767px) {
  .oy-dl-grid {
    grid-template-columns: minmax(0, 1fr);
  }
  .oy-dl-row-hide-sm {
    display: none !important;
  }
  .oy-decks-topbar {
    padding: 8px 10px;
  }
  .oy-dl-toolbar {
    padding: 8px 10px;
  }
}
</style>
"""


def apply_theme():
    """Applies the global color theme and editorial design system."""
    ui.colors(
        primary='#1e1e2e',   # Dark background
        secondary='#cba6f7', # Accent purple
        accent='#89b4fa',    # Accent blue
        dark='#12101a',      # Dark surface
        positive='#6fcf7c',  # Green
        negative='#f38ba8',  # Red
        info='#89b4fa',      # Blue
        warning='#f9e2af'    # Yellow
    )
    # Force dark mode for the page
    ui.dark_mode().enable()


def install_global_styles() -> None:
    """Install the design system once for all NiceGUI pages."""
    ui.add_head_html(GLOBAL_CSS, shared=True)


def page_header(title: str, subtitle: str | None = None):
    """Standard oversized editorial page heading."""
    header = ui.column().classes('gap-1')
    with header:
        ui.label(title).classes('oy-h1')
        if subtitle:
            ui.label(subtitle).classes('oy-sub')
    return header
