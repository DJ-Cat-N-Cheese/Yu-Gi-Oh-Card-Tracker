"""Interactive Manual 2-Deck YGOPro-Style Playtest Board UI (/playtest).

Thin NiceGUI presentation layer over pure-Python ``src.services.playtest_engine``.
Never mutates saved ``.ydk`` deck files.
"""

from __future__ import annotations

import html
import logging
import os
from typing import Any, Dict, List, Optional, Tuple

from nicegui import run, ui

from src.core.persistence import persistence
from src.services.playtest_engine import (
    CardInstance,
    PHASE_ORDER,
    Phase,
    PlayerId,
    PlaytestEngine,
    Zone,
)
from src.services.ygo_api import ygo_service
from src.ui.theme import page_header

logger = logging.getLogger(__name__)

SOLO_DECK_KEY = "__SOLO__"

# Keyboard shortcuts for tabletop actions with strict input-focus & modifier guards.
PLAYTEST_SHORTCUT_JS = """
<script>
(function() {
  if (window.__oyPlaytestShortcutsBound) return;
  window.__oyPlaytestShortcutsBound = true;
  document.addEventListener('keydown', function(e) {
    if (e.ctrlKey || e.metaKey || e.altKey) return;
    var active = document.activeElement;
    var tag = active && active.tagName ? active.tagName.toUpperCase() : '';
    var isEditable = tag === 'INPUT' || tag === 'TEXTAREA' || tag === 'SELECT' || (active && active.isContentEditable);
    if (isEditable) return;
    var root = document.getElementById('oy-playtest-root');
    if (!root) return;
    var key = e.key === ' ' ? 'space' : (e.key || '').toLowerCase();
    var allowed = ['d', 'z', 'y', 'space', 'f', 'p', 'g', 'b', 'h'];
    if (allowed.indexOf(key) === -1) return;
    e.preventDefault();
    root.dispatchEvent(new CustomEvent('playtest_shortcut', {
      detail: { key: key },
      bubbles: true
    }));
  });
})();
</script>
"""


def encode_deck_key(group: str, filename: str) -> str:
    """Encode a (group, filename) pair into a stable dropdown option key."""
    return f"{group}::{filename}"


def decode_deck_key(key: str) -> Tuple[str, str]:
    """Decode an option key back into (group, filename)."""
    if "::" in key:
        group, filename = key.split("::", 1)
        return group, filename
    return "main", key


def format_deck_option_label(group: str, filename: str) -> str:
    """Format a deck dropdown label cleanly across root and nested folders (group/name)."""
    stem = filename[:-4] if filename.lower().endswith(".ydk") else filename
    if not group or group == "main":
        return stem
    return f"{group}/{stem}"


def _list_all_decks_sync() -> List[Tuple[str, str, str]]:
    """Return sorted list of (key, group, filename) across all saved deck groups (including nested folders)."""
    items: List[Tuple[str, str, str]] = []
    groups = sorted(
        persistence.list_deck_groups(),
        key=lambda g: (0 if g == "main" else 1, g.lower()),
    )
    for group in groups:
        for fname in sorted(persistence.list_decks(group), key=lambda f: f.lower()):
            items.append((encode_deck_key(group, fname), group, fname))
    return items


def _resolve_initial_deck_key(
    available: List[Tuple[str, str, str]],
    requested_name: Optional[str],
    requested_group: Optional[str] = None,
) -> Optional[str]:
    """Resolve an optional query param deck name/group to a valid dropdown key."""
    if not available:
        return None
    if requested_name:
        target = requested_name.strip()
        target_ydk = target if target.lower().endswith(".ydk") else f"{target}.ydk"
        # Exact group + filename match first
        if requested_group:
            for key, grp, fname in available:
                if grp == requested_group and fname.lower() == target_ydk.lower():
                    return key
        # Filename match in any group
        for key, _grp, fname in available:
            if fname.lower() == target_ydk.lower():
                return key
    return available[0][0]


def _local_card_image_url(image_id: Optional[int]) -> Optional[str]:
    """Return local cached /images/{id}.jpg URL if the file exists on disk."""
    if not image_id:
        return None
    local_path = os.path.join("data", "images", f"{image_id}.jpg")
    if os.path.exists(local_path):
        return f"/images/{image_id}.jpg"
    return None


def card_tile_accessible_label(card: CardInstance, hide_face: bool = False) -> str:
    """Return a non-leaking title/aria-label for a card tile."""
    if card.face_down or hide_face:
        return "Hidden card" if card.zone == Zone.HAND else "Face-down card"
    return card.name


class PlaytestPage:
    """Controller for the interactive 2-deck manual playtest board."""

    def __init__(
        self,
        initial_p1: Optional[str] = None,
        initial_p1_group: Optional[str] = None,
        initial_p2: Optional[str] = None,
        initial_p2_group: Optional[str] = None,
    ) -> None:
        self.engine = PlaytestEngine(max_history=200)
        self.initial_p1 = initial_p1
        self.initial_p1_group = initial_p1_group
        self.initial_p2 = initial_p2
        self.initial_p2_group = initial_p2_group

        self.available_decks: List[Tuple[str, str, str]] = []
        self.p1_deck_key: Optional[str] = None
        self.p2_deck_key: str = SOLO_DECK_KEY
        self.first_player: PlayerId = "p1"
        self.seed_text: str = ""
        self.duel_started: bool = False

        self.perspective: str = "both"  # 'both' | 'p1' | 'p2'
        self.selected_id: Optional[str] = None
        self.active_tab: str = "actions"  # 'actions' | 'inspector' | 'log'
        self.sidebar_collapsed: bool = False

        self.inspected_player: PlayerId = "p1"
        self.inspected_zone: Zone = Zone.GY
        self.inspector_filter: str = ""
        self.excavated_cards: List[CardInstance] = []
        self.excavated_player: Optional[PlayerId] = None

        self.lp_custom: Dict[PlayerId, str] = {"p1": "-800", "p2": "-800"}
        self.counter_type_input: str = "generic"

        self.api_card_map: Dict[int, Any] = {}

    async def load_initial_data(self) -> None:
        """Load available decks and local card metadata without blocking the UI loop."""
        self.available_decks = await run.io_bound(_list_all_decks_sync)

        # Load local card database metadata for names/ATK/DEF/types
        try:
            cards = await ygo_service.load_card_database()
            self.api_card_map = {c.id: c for c in (cards or [])}
        except Exception as exc:
            logger.warning("Playtest board could not load card DB metadata: %s", exc)
            self.api_card_map = {}

        if self.available_decks:
            self.p1_deck_key = _resolve_initial_deck_key(
                self.available_decks, self.initial_p1, self.initial_p1_group
            )
            if self.initial_p2:
                resolved_p2 = _resolve_initial_deck_key(
                    self.available_decks, self.initial_p2, self.initial_p2_group
                )
                self.p2_deck_key = resolved_p2 or SOLO_DECK_KEY
            elif len(self.available_decks) >= 2:
                # Default P2 to a second deck if available, else Solo
                other = next((k for k, _, _ in self.available_decks if k != self.p1_deck_key), None)
                self.p2_deck_key = other or self.available_decks[0][0]
            else:
                self.p2_deck_key = SOLO_DECK_KEY

        self.render_setup.refresh()
        if self.p1_deck_key:
            await self.start_duel()

    async def start_duel(self) -> None:
        if not self.p1_deck_key:
            ui.notify("Select a Player 1 deck first.", type="warning")
            return

        p1_group, p1_file = decode_deck_key(self.p1_deck_key)
        try:
            p1_deck = await run.io_bound(persistence.load_deck, p1_file, p1_group)
        except Exception as exc:
            ui.notify(f"Failed to load P1 deck: {exc}", type="negative")
            return

        p2_deck = None
        if self.p2_deck_key and self.p2_deck_key != SOLO_DECK_KEY:
            p2_group, p2_file = decode_deck_key(self.p2_deck_key)
            try:
                p2_deck = await run.io_bound(persistence.load_deck, p2_file, p2_group)
            except Exception as exc:
                ui.notify(f"Failed to load P2 deck: {exc}", type="negative")
                return

        seed: Optional[int] = None
        raw_seed = (self.seed_text or "").strip()
        if raw_seed:
            try:
                seed = int(raw_seed)
            except ValueError:
                seed = hash(raw_seed) & 0xFFFFFFFF

        self.engine.start_duel(
            p1_deck,
            p2_deck,
            seed=seed,
            starting_lp=8000,
            opening_hand=5,
            first_player=self.first_player,
            card_metadata=self.api_card_map,
        )
        self.duel_started = True
        self.selected_id = None
        self.excavated_cards = []
        self.excavated_player = None
        self.refresh_all()

    def refresh_all(self) -> None:
        self.render_topbar.refresh()
        self.render_board_workspace.refresh()

    # ------------------------------------------------------------------
    # Action wrappers
    # ------------------------------------------------------------------

    def _clear_excavated(self) -> None:
        self.excavated_cards = []
        self.excavated_player = None

    def _do_undo(self) -> bool:
        if self.engine.undo():
            self.selected_id = None
            self._clear_excavated()
            self.refresh_all()
            return True
        return False

    def _do_redo(self) -> bool:
        if self.engine.redo():
            self.selected_id = None
            self._clear_excavated()
            self.refresh_all()
            return True
        return False

    def _safe_action(self, fn, *args, **kwargs) -> bool:
        try:
            fn(*args, **kwargs)
            if fn in (self.engine.shuffle_deck, self.engine.reset_duel, self.engine.start_duel):
                self._clear_excavated()
            elif self.excavated_cards and self.excavated_player is not None:
                moved_id = args[0] if (fn == self.engine.move_card and args) else None
                deck_ids = {c.instance_id for c in self.engine.state.players[self.excavated_player].main_deck}
                self.excavated_cards = [
                    c for c in self.excavated_cards
                    if c.instance_id != moved_id and c.instance_id in deck_ids
                ]
                if not self.excavated_cards:
                    self.excavated_player = None
            self.refresh_all()
            return True
        except (ValueError, KeyError) as exc:
            ui.notify(str(exc), type="warning")
            return False

    def handle_shortcut(self, key: str) -> None:
        if not self.duel_started:
            return
        bottom_player: PlayerId = "p2" if self.perspective == "p2" else "p1"
        if key == "d":
            self._safe_action(self.engine.draw, bottom_player, 1)
        elif key == "z":
            self._do_undo()
        elif key == "y":
            self._do_redo()
        elif key == "space":
            self._safe_action(self.engine.next_phase)
        elif self.selected_id:
            card = self.engine.find_card(self.selected_id)
            if card is None:
                self.selected_id = None
                return
            if key == "f":
                self._safe_action(self.engine.toggle_face_down, self.selected_id)
            elif key == "p":
                self._safe_action(self.engine.toggle_battle_position, self.selected_id)
            elif key == "g":
                self._safe_action(self.engine.move_card, self.selected_id, card.owner, Zone.GY)
                self.selected_id = None
                self.refresh_all()
            elif key == "b":
                self._safe_action(self.engine.move_card, self.selected_id, card.owner, Zone.BANISHED)
                self.selected_id = None
                self.refresh_all()
            elif key == "h":
                self._safe_action(self.engine.move_card, self.selected_id, card.owner, Zone.HAND)

    def select_card(self, instance_id: str) -> None:
        self.selected_id = instance_id
        self.active_tab = "actions"
        if self.sidebar_collapsed:
            self.sidebar_collapsed = False
        self.refresh_all()

    def place_selected_in_slot(self, target_player: PlayerId, target_zone: Zone, slot_index: Optional[int]) -> None:
        if not self.selected_id:
            return
        card = self.engine.find_card(self.selected_id)
        if card is None:
            self.selected_id = None
            return
        tp = card.controller if target_zone == Zone.EMZ else target_player
        self._safe_action(
            self.engine.move_card,
            self.selected_id,
            tp,
            target_zone,
            target_slot=slot_index,
        )

    def open_pile(self, player: PlayerId, zone: Zone) -> None:
        self.inspected_player = player
        self.inspected_zone = zone
        if zone == Zone.MAIN_DECK:
            self.engine.mark_deck_searched(player)
        self.active_tab = "inspector"
        if self.sidebar_collapsed:
            self.sidebar_collapsed = False
        self.refresh_all()

    def excavate_top(self, player: PlayerId, count: int = 3) -> None:
        cards = self.engine.excavate(player, count)
        self.excavated_cards = cards
        self.excavated_player = player
        self.active_tab = "inspector"
        self.refresh_all()

    def apply_custom_lp(self, player: PlayerId) -> None:
        raw = (self.lp_custom.get(player) or "").strip()
        if not raw:
            return
        try:
            val = int(raw)
        except ValueError:
            ui.notify("Enter a valid integer LP delta (e.g. -800 or 1000).", type="warning")
            return
        if val != 0:
            self._safe_action(self.engine.adjust_lp, player, val, "delta")

    def reset_duel(self) -> None:
        if not self.duel_started:
            return
        self._safe_action(self.engine.reset_duel, True)
        self.selected_id = None
        self.refresh_all()

    # ------------------------------------------------------------------
    # UI Builders
    # ------------------------------------------------------------------

    @ui.refreshable
    def render_setup(self) -> None:
        with ui.card().classes("w-full p-4 mb-3"):
            if not self.available_decks:
                with ui.column().classes("oy-empty-state w-full py-6"):
                    ui.icon("style", size="lg").classes("oy-text-accent")
                    ui.label("No saved decks found yet").classes("text-base font-bold text-white")
                    ui.label(
                        "Create or import at least one .ydk deck in the Deck Builder to launch a playtest."
                    ).classes("text-xs oy-text-muted")
                    ui.button(
                        "Open Deck Builder",
                        icon="arrow_forward",
                        on_click=lambda: ui.navigate.to("/decks"),
                    ).props("no-caps color=secondary")
                return

            deck_options = {
                key: format_deck_option_label(grp, fname)
                for key, grp, fname in self.available_decks
            }
            p2_options = {SOLO_DECK_KEY: "Solo / Goldfish (Empty P2)"}
            p2_options.update(deck_options)

            with ui.row().classes("w-full items-end gap-3 flex-wrap"):
                ui.select(
                    deck_options,
                    value=self.p1_deck_key,
                    label="Player 1 Deck (Bottom)",
                    on_change=lambda e: setattr(self, "p1_deck_key", e.value),
                ).props("dense outlined dark").classes("min-w-[210px]")

                ui.select(
                    p2_options,
                    value=self.p2_deck_key,
                    label="Player 2 Deck (Top)",
                    on_change=lambda e: setattr(self, "p2_deck_key", e.value),
                ).props("dense outlined dark").classes("min-w-[220px]")

                ui.select(
                    {"p1": "P1 Goes First", "p2": "P2 Goes First"},
                    value=self.first_player,
                    label="Turn Order",
                    on_change=lambda e: setattr(self, "first_player", e.value),
                ).props("dense outlined dark").classes("min-w-[140px]")

                ui.input(
                    label="Seed (optional)",
                    value=self.seed_text,
                    placeholder="Random",
                    on_change=lambda e: setattr(self, "seed_text", e.value or ""),
                ).props("dense outlined dark").classes("w-[120px]")

                ui.button(
                    "Start Duel",
                    icon="play_arrow",
                    on_click=self.start_duel,
                ).props("dense no-caps color=secondary").classes("btn-accent px-3")

                ui.button(
                    "Reset",
                    icon="restart_alt",
                    on_click=self.reset_duel,
                ).props("outline dense no-caps color=negative")

                ui.space()

                ui.select(
                    {
                        "both": "Both Hands Visible",
                        "p1": "Play P1 (Hide P2 Hand)",
                        "p2": "Play P2 (Flip Board)",
                    },
                    value=self.perspective,
                    label="Perspective",
                    on_change=lambda e: (setattr(self, "perspective", e.value), self.refresh_all()),
                ).props("dense outlined dark").classes("min-w-[190px]")

                ui.button(
                    "Inspector" if self.sidebar_collapsed else "Hide Rail",
                    icon="chevron_left" if self.sidebar_collapsed else "chevron_right",
                    on_click=lambda: (
                        setattr(self, "sidebar_collapsed", not self.sidebar_collapsed),
                        self.render_setup.refresh(),
                        self.render_board_workspace.refresh(),
                    ),
                ).props("outline dense no-caps color=white")

    @ui.refreshable
    def render_topbar(self) -> None:
        if not self.duel_started:
            return
        st = self.engine.state

        with ui.card().classes("w-full p-3 mb-3"):
            with ui.row().classes("w-full items-center justify-between gap-3 flex-wrap"):
                self._render_lp_block("p1")

                # Turn & Phase stepper
                with ui.row().classes(
                    "items-center gap-1 px-2 py-1.5 rounded-lg bg-[#13111f] border border-white/10 flex-wrap"
                ):
                    ui.label(f"T{st.turn} · {st.active_player.upper()}").classes(
                        "oy-mono text-xs font-bold px-2 py-0.5 rounded-full bg-purple-500/20 text-purple-200 border border-purple-400/40"
                    )
                    for ph in PHASE_ORDER:
                        is_active = st.phase == ph
                        btn = ui.button(
                            ph.value,
                            on_click=lambda p=ph: self._safe_action(self.engine.set_phase, p),
                        ).props(f"dense flat no-caps size=sm {'color=secondary' if is_active else 'color=grey-4'}")
                        if is_active:
                            btn.classes("btn-accent font-bold px-2 rounded")
                        else:
                            btn.classes("oy-mono text-xs px-2")

                    ui.button(
                        "End Turn",
                        on_click=lambda: self._safe_action(self.engine.next_turn),
                    ).props("dense no-caps size=sm color=secondary").classes("btn-accent ml-1 px-2")

                self._render_lp_block("p2")

                # Utilities: Coin, Die, Undo, Redo
                with ui.row().classes("items-center gap-1.5 flex-wrap"):
                    coin_lbl = f"Coin: {st.last_coin or '—'}"
                    die_lbl = f"d6: {st.last_die if st.last_die is not None else '—'}"
                    ui.button(
                        coin_lbl,
                        icon="monetization_on",
                        on_click=lambda: self._safe_action(self.engine.flip_coin),
                    ).props("outline dense no-caps size=sm color=white")
                    ui.button(
                        die_lbl,
                        icon="casino",
                        on_click=lambda: self._safe_action(self.engine.roll_die),
                    ).props("outline dense no-caps size=sm color=white")

                    undo_btn = ui.button(
                        "Undo",
                        icon="undo",
                        on_click=self._do_undo,
                    ).props("outline dense no-caps size=sm color=white").tooltip("Undo (Z)")
                    if not self.engine.can_undo:
                        undo_btn.disable()

                    redo_btn = ui.button(
                        "Redo",
                        icon="redo",
                        on_click=self._do_redo,
                    ).props("outline dense no-caps size=sm color=white").tooltip("Redo (Y)")
                    if not self.engine.can_redo:
                        redo_btn.disable()

    def _render_lp_block(self, player: PlayerId) -> None:
        st = self.engine.state
        board = st.players[player]
        active_cls = " active-turn" if st.active_player == player else ""
        with ui.row().classes(f"oy-pt-lp-block{active_cls} items-center gap-2 flex-wrap"):
            with ui.column().classes("gap-0 min-w-[92px]"):
                ui.label(f"{player.upper()} · {board.deck_name}").classes(
                    "text-[11px] font-bold oy-text-muted truncate max-w-[140px]"
                )
                ui.label(str(board.lp)).classes("oy-mono text-xl font-extrabold text-white leading-tight")
            with ui.row().classes("items-center gap-1 flex-wrap"):
                for delta in (-1000, -500, -100):
                    ui.button(
                        str(delta),
                        on_click=lambda p=player, d=delta: self._safe_action(self.engine.adjust_lp, p, d, "delta"),
                    ).props("dense outline no-caps size=xs color=negative")
                for delta in (100, 500, 1000):
                    ui.button(
                        f"+{delta}",
                        on_click=lambda p=player, d=delta: self._safe_action(self.engine.adjust_lp, p, d, "delta"),
                    ).props("dense outline no-caps size=xs color=positive")
                ui.button(
                    "½",
                    on_click=lambda p=player: self._safe_action(self.engine.adjust_lp, p, 0, "halve"),
                ).props("dense outline no-caps size=xs color=warning").tooltip("Halve LP")
                ui.input(
                    value=self.lp_custom[player],
                    on_change=lambda e, p=player: self.lp_custom.__setitem__(p, e.value or ""),
                ).props(f'dense outlined dark input-class="oy-mono text-xs" aria-label="Custom LP for {player.upper()}"').classes("w-[62px]")
                ui.button(
                    "Go",
                    on_click=lambda p=player: self.apply_custom_lp(p),
                ).props("dense outline no-caps size=xs color=white")

    @ui.refreshable
    def render_board_workspace(self) -> None:
        if not self.duel_started:
            return
        ws_cls = "oy-pt-workspace oy-pt-sidebar-collapsed" if self.sidebar_collapsed else "oy-pt-workspace"
        with ui.element("div").classes(ws_cls):
            self._render_playmat()
            if not self.sidebar_collapsed:
                self._render_side_drawer()

    def _render_card_tile(self, card: CardInstance, hide_face: bool = False, in_hand: bool = False) -> None:
        is_sel = self.selected_id == card.instance_id
        is_down = card.face_down or hide_face
        classes = [
            "oy-pt-card",
            f"type-{card.card_type}",
            "pos-def" if (card.is_defense and not in_hand) else "",
            "face-down" if is_down else "",
            "has-xyz" if card.attached_xyz else "",
            "selected" if is_sel else "",
            "oy-pt-hand-card" if in_hand else "",
        ]
        cls_str = " ".join(c for c in classes if c)
        safe_label = html.escape(card_tile_accessible_label(card, hide_face=hide_face), quote=True)
        tile = ui.element("button").classes(cls_str).props(
            f'type="button" title="{safe_label}" aria-label="{safe_label}"'
        )
        tile.on("click", lambda cid=card.instance_id: self.select_card(cid))

        with tile:
            if is_down:
                lbl = "HIDDEN" if card.zone == Zone.HAND else "FACE-DOWN"
                ui.label(lbl).classes("oy-pt-card-name text-white")
                if card.zone in (Zone.MMZ, Zone.EMZ):
                    ui.label("DEF" if card.is_defense else "ATK").classes("oy-pt-mini-tag pos mt-1")
                elif card.zone in (Zone.STZ, Zone.FIELD_ZONE):
                    ui.label("SET").classes("oy-pt-mini-tag pos mt-1")
                return

            img_url = _local_card_image_url(card.image_id)
            if img_url:
                ui.image(img_url).classes("w-full h-10 object-cover rounded mb-1 opacity-90")

            ui.label(card.name).classes("oy-pt-card-name")

            badges: List[Tuple[str, str]] = []
            if card.zone in (Zone.MMZ, Zone.EMZ):
                badges.append(("DEF" if card.is_defense else "ATK", "pos"))
            if card.attached_xyz:
                badges.append((f"{len(card.attached_xyz)} MAT", "xyz"))
            if card.total_counters > 0:
                badges.append((f"{card.total_counters} CTR", "ctr"))
            if card.is_token:
                badges.append(("TOKEN", "tok"))

            if badges:
                with ui.row().classes("gap-1 flex-wrap mt-1"):
                    for text, kind in badges:
                        ui.label(text).classes(f"oy-pt-mini-tag {kind}")

            with ui.row().classes("w-full justify-between items-center mt-1 oy-mono text-[10px] font-bold oy-text-muted"):
                if card.atk is not None:
                    ui.label(str(card.atk))
                    ui.label(str(card.def_) if card.def_ is not None else "LINK")
                else:
                    ui.label(card.card_type.upper())

    def _render_empty_slot(
        self,
        player: PlayerId,
        zone: Zone,
        slot_index: Optional[int],
        label: str,
        extra_cls: str = "",
        pend_badge: Optional[Tuple[str, str]] = None,
    ) -> None:
        selected_card = self.engine.find_card(self.selected_id) if self.selected_id else None
        can_place = selected_card is not None and (
            zone == Zone.EMZ or selected_card.controller == player
        )
        cls_str = f"oy-pt-slot {extra_cls}" + (" oy-pt-slot-target" if can_place else "")
        tag = "button" if can_place else "div"
        el = ui.element(tag).classes(cls_str)
        if can_place:
            el.props(f'type="button" aria-label="Place selected card in {player.upper()} {label}"')
            el.on(
                "click",
                lambda p=player, z=zone, idx=slot_index: self.place_selected_in_slot(p, z, idx),
            )
        with el:
            if pend_badge:
                ui.label(pend_badge[0]).classes(f"oy-pt-pend-badge {pend_badge[1]}")
            ui.label(label).classes("oy-pt-zone-label")
            if can_place:
                ui.label("Place here").classes("text-[10px] font-bold oy-text-green")

    def _render_pile_slot(
        self,
        player: PlayerId,
        zone: Zone,
        label: str,
        count: int,
        sub: str = "",
        compact: bool = False,
        is_deck_out: bool = False,
    ) -> None:
        cls = "oy-pt-slot oy-pt-slot-pile" + (" oy-pt-slot-pile-empty" if is_deck_out else "")
        if compact:
            cls += " min-h-[48px] p-1"
        btn = ui.element("button").classes(cls).props(
            f'type="button" aria-label="{player.upper()} {label} ({count} cards)"'
        )
        btn.on("click", lambda p=player, z=zone: self.open_pile(p, z))
        with btn:
            ui.label(label).classes("oy-pt-zone-label")
            ui.label(str(count)).classes(
                f"oy-mono font-extrabold {'text-sm' if compact else 'text-lg'} "
                f"{'text-red-300' if is_deck_out else 'text-white'}"
            )
            if sub and not compact:
                ui.label(sub).classes("text-[10px] oy-text-muted truncate max-w-full")

    def _render_hand_bar(self, player: PlayerId, hide_face: bool, is_bottom: bool) -> None:
        board = self.engine.state.players[player]
        with ui.element("div").classes("oy-pt-hand-bar"):
            with ui.row().classes("w-full items-center justify-between gap-2 flex-wrap"):
                ui.label(f"{player.upper()} Hand · {board.deck_name}").classes("text-xs font-bold oy-text-muted")
                with ui.row().classes("items-center gap-1.5"):
                    ui.label(f"{len(board.hand)} cards").classes(
                        "text-[11px] font-bold px-2 py-0.5 rounded-full bg-white/10 text-white"
                    )
                    draw_btn = ui.button(
                        "Draw (D)" if is_bottom else "Draw",
                        on_click=lambda p=player: self._safe_action(self.engine.draw, p, 1),
                    ).props(f"dense no-caps size=xs {'color=secondary' if is_bottom else 'outline color=white'}")
                    if is_bottom:
                        draw_btn.classes("btn-accent")
                    if not board.main_deck:
                        draw_btn.disable()
                    ui.button(
                        "+ Token",
                        on_click=lambda p=player: self._safe_action(self.engine.spawn_token, p),
                    ).props("outline dense no-caps size=xs color=white")

            with ui.element("div").classes("oy-pt-hand-scroll"):
                if not board.hand:
                    ui.label("Hand empty").classes("text-xs oy-text-muted py-2 px-1")
                else:
                    for card in board.hand:
                        self._render_card_tile(card, hide_face=hide_face, in_hand=True)

    def _render_playmat(self) -> None:
        st = self.engine.state
        top_p: PlayerId = "p1" if self.perspective == "p2" else "p2"
        bot_p: PlayerId = "p2" if self.perspective == "p2" else "p1"
        hide_top = self.perspective != "both"

        top_b = st.players[top_p]
        bot_b = st.players[bot_p]

        with ui.element("div").classes("oy-pt-playmat"):
            # Top player hand
            self._render_hand_bar(top_p, hide_face=hide_top, is_bottom=False)

            # Unified 7-column horizontal scroll grid
            with ui.element("div").classes("oy-pt-grid-scroll"):
                with ui.element("div").classes("oy-pt-grid-inner"):
                    # Row 1: Top Backrow [Deck] [S&T 1..5] [Extra]
                    with ui.element("div").classes("oy-pt-zone-row"):
                        self._render_pile_slot(
                            top_p,
                            Zone.MAIN_DECK,
                            f"{top_p.upper()} Deck",
                            len(top_b.main_deck),
                            "Deck Out" if not top_b.main_deck else "Inspect",
                            is_deck_out=(not top_b.main_deck and not (st.is_solo and top_p == "p2")),
                        )
                        for idx, card in enumerate(top_b.stz):
                            pend = ("◀ P", "oy-pt-pend-left") if idx == 0 else (("P ▶", "oy-pt-pend-right") if idx == 4 else None)
                            extra_cls = "has-pend" if pend else ""
                            if card:
                                with ui.element("div").classes(f"oy-pt-slot {extra_cls}"):
                                    if pend:
                                        ui.label(pend[0]).classes(f"oy-pt-pend-badge {pend[1]}")
                                    self._render_card_tile(card)
                            else:
                                self._render_empty_slot(top_p, Zone.STZ, idx, f"S&T {idx + 1}", extra_cls, pend)
                        self._render_pile_slot(
                            top_p, Zone.EXTRA_DECK, f"{top_p.upper()} Extra", len(top_b.extra_deck), "Inspect"
                        )

                    # Row 2: Top Monsters [GY/Banish] [MMZ 1..5] [Field]
                    with ui.element("div").classes("oy-pt-zone-row"):
                        with ui.element("div").classes("grid grid-rows-2 gap-1.5"):
                            self._render_pile_slot(top_p, Zone.GY, f"{top_p.upper()} GY", len(top_b.gy), compact=True)
                            self._render_pile_slot(top_p, Zone.BANISHED, "Banish", len(top_b.banished), compact=True)
                        for idx, card in enumerate(top_b.mmz):
                            if card:
                                with ui.element("div").classes("oy-pt-slot"):
                                    self._render_card_tile(card)
                            else:
                                self._render_empty_slot(top_p, Zone.MMZ, idx, f"MMZ {idx + 1}")
                        if top_b.field_zone:
                            with ui.element("div").classes("oy-pt-slot"):
                                self._render_card_tile(top_b.field_zone)
                        else:
                            self._render_empty_slot(top_p, Zone.FIELD_ZONE, None, "Field")

                    # Row 3: Shared EMZ
                    with ui.element("div").classes("oy-pt-zone-row items-center"):
                        ui.label(f"{top_p.upper()} ↑").classes("text-center text-xs font-bold oy-text-muted")
                        ui.element("div")
                        if st.emz[0]:
                            with ui.element("div").classes("oy-pt-slot oy-pt-slot-emz"):
                                self._render_card_tile(st.emz[0])
                        else:
                            self._render_empty_slot(bot_p, Zone.EMZ, 0, "EMZ Left", "oy-pt-slot-emz")
                        ui.label(f"T{st.turn} · {st.phase.value}").classes(
                            "text-center oy-mono text-xs font-bold px-2 py-1 rounded-full bg-purple-500/20 text-purple-200 border border-purple-400/40"
                        )
                        if st.emz[1]:
                            with ui.element("div").classes("oy-pt-slot oy-pt-slot-emz"):
                                self._render_card_tile(st.emz[1])
                        else:
                            self._render_empty_slot(bot_p, Zone.EMZ, 1, "EMZ Right", "oy-pt-slot-emz")
                        ui.element("div")
                        ui.label(f"{bot_p.upper()} ↓").classes("text-center text-xs font-bold oy-text-muted")

                    # Row 4: Bottom Monsters [Field] [MMZ 1..5] [GY/Banish]
                    with ui.element("div").classes("oy-pt-zone-row"):
                        if bot_b.field_zone:
                            with ui.element("div").classes("oy-pt-slot"):
                                self._render_card_tile(bot_b.field_zone)
                        else:
                            self._render_empty_slot(bot_p, Zone.FIELD_ZONE, None, "Field")
                        for idx, card in enumerate(bot_b.mmz):
                            if card:
                                with ui.element("div").classes("oy-pt-slot"):
                                    self._render_card_tile(card)
                            else:
                                self._render_empty_slot(bot_p, Zone.MMZ, idx, f"MMZ {idx + 1}")
                        with ui.element("div").classes("grid grid-rows-2 gap-1.5"):
                            self._render_pile_slot(bot_p, Zone.GY, f"{bot_p.upper()} GY", len(bot_b.gy), compact=True)
                            self._render_pile_slot(bot_p, Zone.BANISHED, "Banish", len(bot_b.banished), compact=True)

                    # Row 5: Bottom Backrow [Extra] [S&T 1..5] [Deck]
                    with ui.element("div").classes("oy-pt-zone-row"):
                        self._render_pile_slot(
                            bot_p, Zone.EXTRA_DECK, f"{bot_p.upper()} Extra", len(bot_b.extra_deck), "Inspect"
                        )
                        for idx, card in enumerate(bot_b.stz):
                            pend = ("◀ P", "oy-pt-pend-left") if idx == 0 else (("P ▶", "oy-pt-pend-right") if idx == 4 else None)
                            extra_cls = "has-pend" if pend else ""
                            if card:
                                with ui.element("div").classes(f"oy-pt-slot {extra_cls}"):
                                    if pend:
                                        ui.label(pend[0]).classes(f"oy-pt-pend-badge {pend[1]}")
                                    self._render_card_tile(card)
                            else:
                                self._render_empty_slot(bot_p, Zone.STZ, idx, f"S&T {idx + 1}", extra_cls, pend)
                        self._render_pile_slot(
                            bot_p,
                            Zone.MAIN_DECK,
                            f"{bot_p.upper()} Deck",
                            len(bot_b.main_deck),
                            "Deck Out" if not bot_b.main_deck else "Inspect",
                            is_deck_out=(not bot_b.main_deck and not (st.is_solo and bot_p == "p2")),
                        )

            # Bottom player hand
            self._render_hand_bar(bot_p, hide_face=False, is_bottom=True)

    def _render_side_drawer(self) -> None:
        with ui.card().classes("w-full p-3 flex flex-col gap-3"):
            with ui.row().classes("w-full grid grid-cols-3 gap-1 p-1 rounded-lg bg-[#13111f] border border-white/10"):
                for key, label in (("actions", "Actions"), ("inspector", "Zones"), ("log", "Log")):
                    is_act = self.active_tab == key
                    btn = ui.button(
                        label,
                        on_click=lambda k=key: (setattr(self, "active_tab", k), self.render_board_workspace.refresh()),
                    ).props(f"dense flat no-caps size=sm {'color=secondary' if is_act else 'color=grey-4'}")
                    if is_act:
                        btn.classes("btn-accent font-bold rounded")

            if self.active_tab == "actions":
                self._render_card_actions_pane()
            elif self.active_tab == "inspector":
                self._render_zone_inspector_pane()
            else:
                self._render_log_pane()

    def _render_card_actions_pane(self) -> None:
        card = self.engine.find_card(self.selected_id) if self.selected_id else None
        if card is None:
            with ui.column().classes("w-full p-3 rounded-lg bg-[#13111f] border border-white/10 gap-2"):
                ui.label("No card selected").classes("text-sm font-bold text-white")
                ui.label(
                    "Click any card on the board or in hand to flip, change ATK/DEF, manage Xyz materials, "
                    "adjust counters, or move between zones. Shortcuts: D Draw · Z Undo · Y Redo · Space Phase · "
                    "F Flip · P ATK/DEF · G GY · B Banish · H Hand."
                ).classes("text-xs oy-text-muted")
            return

        p = card.controller
        owner_board = self.engine.state.players[p]
        with ui.column().classes("w-full p-3 rounded-lg bg-[#13111f] border border-white/10 gap-2.5"):
            with ui.row().classes("w-full justify-between items-center"):
                ui.label(f"{p.upper()} · {card.zone.value}").classes(
                    "text-[11px] font-bold px-2 py-0.5 rounded-full bg-purple-500/20 text-purple-200 border border-purple-400/40"
                )
                ui.label(f"{card.position.value}").classes("oy-mono text-[11px] oy-text-muted")

            ui.label(card.name).classes("text-sm font-extrabold text-white leading-snug")
            stats_txt = (
                f"ATK {card.atk} / DEF {card.def_ if card.def_ is not None else 'LINK'}"
                if card.atk is not None
                else card.card_type.upper()
            )
            ui.label(f"{stats_txt} · Counters: {card.total_counters}").classes("oy-mono text-xs oy-text-muted")

            ui.label("STATE & COUNTERS").classes("oy-label mt-1")
            with ui.element("div").classes("grid grid-cols-2 gap-1.5 w-full"):
                ui.button(
                    "Flip (F)",
                    on_click=lambda cid=card.instance_id: self._safe_action(self.engine.toggle_face_down, cid),
                ).props("outline dense no-caps size=sm color=white")
                ui.button(
                    "ATK/DEF (P)",
                    on_click=lambda cid=card.instance_id: self._safe_action(self.engine.toggle_battle_position, cid),
                ).props("outline dense no-caps size=sm color=white")
                ui.button(
                    "+1 Counter",
                    on_click=lambda cid=card.instance_id: self._safe_action(
                        self.engine.adjust_counters, cid, self.counter_type_input, 1
                    ),
                ).props("outline dense no-caps size=sm color=warning")
                ui.button(
                    "-1 Counter",
                    on_click=lambda cid=card.instance_id: self._safe_action(
                        self.engine.adjust_counters, cid, self.counter_type_input, -1
                    ),
                ).props("outline dense no-caps size=sm color=white")

            if card.zone in (Zone.MMZ, Zone.EMZ) and not card.is_token:
                top_gy = owner_board.gy[0] if owner_board.gy else None
                attach_btn = ui.button(
                    f"Attach Top GY ({top_gy.name[:16]})" if top_gy else "Attach Top GY (Empty)",
                    on_click=lambda tid=card.instance_id, sid=(top_gy.instance_id if top_gy else ""): (
                        self._safe_action(self.engine.attach_material, sid, tid) if sid else None
                    ),
                ).props("outline dense no-caps size=sm color=accent").classes("w-full")
                if not top_gy:
                    attach_btn.disable()

            if card.is_token:
                ui.button(
                    "Remove Token",
                    icon="delete_outline",
                    on_click=lambda cid=card.instance_id: (
                        self._safe_action(self.engine.remove_token, cid)
                        and (setattr(self, "selected_id", None) or True)
                        and self.refresh_all()
                    ),
                ).props("outline dense no-caps size=sm color=negative").classes("w-full")

            if card.attached_xyz:
                ui.label(f"XYZ MATERIALS ({len(card.attached_xyz)})").classes("oy-label mt-1")
                for mat in card.attached_xyz:
                    with ui.row().classes(
                        "w-full items-center justify-between gap-1 px-2 py-1 rounded bg-white/5"
                    ):
                        ui.label(mat.name).classes("text-xs text-white truncate max-w-[140px]")
                        with ui.row().classes("gap-1 shrink-0"):
                            ui.button(
                                "→GY",
                                on_click=lambda mid=mat.instance_id: self._safe_action(
                                    self.engine.detach_material, mid, Zone.GY
                                ),
                            ).props("dense outline no-caps size=xs color=white")
                            ui.button(
                                "→Hand",
                                on_click=lambda mid=mat.instance_id: self._safe_action(
                                    self.engine.detach_material, mid, Zone.HAND
                                ),
                            ).props("dense outline no-caps size=xs color=white")

            ui.label("MOVE TO ZONE").classes("oy-label mt-1")
            with ui.element("div").classes("grid grid-cols-2 gap-1.5 w-full"):
                move_targets: List[Tuple[str, Zone, Dict[str, Any]]] = [
                    ("Main Monster", Zone.MMZ, {}),
                    ("Spell / Trap", Zone.STZ, {}),
                    ("Extra Monster", Zone.EMZ, {}),
                    ("Field Zone", Zone.FIELD_ZONE, {}),
                    ("Hand (H)", Zone.HAND, {}),
                    ("Graveyard (G)", Zone.GY, {}),
                    ("Banished (B)", Zone.BANISHED, {}),
                    ("Banish Face-Down", Zone.BANISHED, {"face_down": True}),
                    ("Extra Deck", Zone.EXTRA_DECK, {}),
                    ("Deck Top", Zone.MAIN_DECK, {"deck_position": "top"}),
                    ("Deck Bottom", Zone.MAIN_DECK, {"deck_position": "bottom"}),
                ]
                for lbl, tz, extra_kw in move_targets:
                    def _do_move(cid=card.instance_id, owner=card.owner, ctrl=card.controller, zone=tz, kw=extra_kw):
                        tp = owner if zone in (Zone.GY, Zone.BANISHED, Zone.MAIN_DECK, Zone.EXTRA_DECK, Zone.HAND) else ctrl
                        ok = self._safe_action(self.engine.move_card, cid, tp, zone, **kw)
                        if ok and zone in (Zone.GY, Zone.BANISHED, Zone.MAIN_DECK, Zone.EXTRA_DECK):
                            self.selected_id = None
                            self.refresh_all()

                    ui.button(lbl, on_click=_do_move).props("outline dense no-caps size=sm color=white")

    def _render_zone_inspector_pane(self) -> None:
        st = self.engine.state
        piles: List[Tuple[PlayerId, Zone, str]] = [
            ("p1", Zone.GY, "P1 GY"),
            ("p1", Zone.BANISHED, "P1 Ban"),
            ("p1", Zone.EXTRA_DECK, "P1 Ext"),
            ("p1", Zone.MAIN_DECK, "P1 Deck"),
            ("p2", Zone.GY, "P2 GY"),
            ("p2", Zone.BANISHED, "P2 Ban"),
            ("p2", Zone.EXTRA_DECK, "P2 Ext"),
            ("p2", Zone.MAIN_DECK, "P2 Deck"),
        ]
        with ui.row().classes("w-full gap-1 flex-wrap"):
            for p, z, lbl in piles:
                cnt = len(self._get_pile_list(p, z))
                is_act = self.inspected_player == p and self.inspected_zone == z
                btn = ui.button(
                    f"{lbl} ({cnt})",
                    on_click=lambda pl=p, zn=z: self.open_pile(pl, zn),
                ).props(f"dense no-caps size=xs {'color=secondary' if is_act else 'outline color=white'}")
                if is_act:
                    btn.classes("btn-accent")

        board = st.players[self.inspected_player]
        if self.inspected_zone == Zone.MAIN_DECK:
            with ui.row().classes("w-full gap-1.5 flex-wrap"):
                ui.button(
                    "Shuffle",
                    icon="shuffle",
                    on_click=lambda p=self.inspected_player: self._safe_action(self.engine.shuffle_deck, p),
                ).props("dense no-caps size=xs color=secondary").classes("btn-accent")
                ui.button(
                    "Mill 1",
                    on_click=lambda p=self.inspected_player: self._safe_action(self.engine.mill, p, 1),
                ).props("outline dense no-caps size=xs color=white")
                ui.button(
                    "Excavate 3",
                    on_click=lambda p=self.inspected_player: self.excavate_top(p, 3),
                ).props("outline dense no-caps size=xs color=accent")

            if board.deck_searched:
                with ui.row().classes(
                    "w-full items-center justify-between gap-2 px-2.5 py-2 rounded-lg bg-amber-500/15 border border-amber-400/50"
                ):
                    ui.label("Main Deck viewed — shuffle after searching?").classes("text-xs text-amber-200 font-semibold")
                    ui.button(
                        "Shuffle Now",
                        on_click=lambda p=self.inspected_player: self._safe_action(self.engine.shuffle_deck, p),
                    ).props("dense no-caps size=xs color=warning")

        if self.excavated_cards and self.excavated_player == self.inspected_player:
            with ui.column().classes("w-full p-2 rounded-lg bg-blue-500/10 border border-blue-400/40 gap-1.5"):
                ui.label(f"Excavated Top {len(self.excavated_cards)} ({self.excavated_player.upper()})").classes(
                    "text-xs font-bold text-blue-200"
                )
                for c in self.excavated_cards:
                    with ui.row().classes("w-full items-center justify-between gap-1"):
                        ui.label(c.name).classes("text-xs text-white truncate max-w-[130px]")
                        with ui.row().classes("gap-1"):
                            ui.button(
                                "Hand",
                                on_click=lambda cid=c.instance_id, pl=self.excavated_player: self._safe_action(
                                    self.engine.move_card, cid, pl, Zone.HAND
                                ),
                            ).props("dense outline no-caps size=xs color=white")
                            ui.button(
                                "GY",
                                on_click=lambda cid=c.instance_id, pl=self.excavated_player: self._safe_action(
                                    self.engine.move_card, cid, pl, Zone.GY
                                ),
                            ).props("dense outline no-caps size=xs color=white")
                            ui.button(
                                "Bot",
                                on_click=lambda cid=c.instance_id, pl=self.excavated_player: self._safe_action(
                                    self.engine.move_card, cid, pl, Zone.MAIN_DECK, deck_position="bottom"
                                ),
                            ).props("dense outline no-caps size=xs color=white")

        ui.input(
            value=self.inspector_filter,
            placeholder="Filter cards in zone…",
            on_change=lambda e: (
                setattr(self, "inspector_filter", e.value or ""),
                self._render_inspector_list.refresh(),
            ),
        ).props("dense outlined dark clearable debounce=120").classes("w-full")

        self._render_inspector_list()

    @ui.refreshable
    def _render_inspector_list(self) -> None:
        pile_cards = self._get_pile_list(self.inspected_player, self.inspected_zone)
        q = self.inspector_filter.strip().lower()
        filtered = [c for c in pile_cards if not q or q in c.name.lower()]

        with ui.column().classes("w-full gap-1.5 max-h-[340px] overflow-y-auto"):
            if not filtered:
                ui.label(
                    f"No cards in {self.inspected_player.upper()} {self.inspected_zone.value}"
                    + (" matching filter." if q else ".")
                ).classes("text-xs oy-text-muted p-2")
                return

            for c in filtered:
                with ui.column().classes("w-full p-2 rounded-lg bg-[#13111f] border border-white/10 gap-1"):
                    with ui.row().classes("w-full justify-between items-baseline gap-1"):
                        name_txt = f"{c.name} [FD]" if c.face_down else c.name
                        ui.label(name_txt).classes("text-xs font-bold text-white truncate max-w-[200px]")
                        ui.label(str(c.atk) if c.atk is not None else c.card_type.upper()).classes(
                            "oy-mono text-[11px] oy-text-muted"
                        )
                    with ui.row().classes("gap-1 flex-wrap"):
                        ui.button(
                            "→ Hand",
                            on_click=lambda cid=c.instance_id, pl=self.inspected_player: self._safe_action(
                                self.engine.move_card, cid, pl, Zone.HAND
                            ),
                        ).props("dense outline no-caps size=xs color=white")
                        ui.button(
                            "→ MMZ",
                            on_click=lambda cid=c.instance_id, pl=self.inspected_player: self._safe_action(
                                self.engine.move_card, cid, pl, Zone.MMZ
                            ),
                        ).props("dense outline no-caps size=xs color=white")
                        if self.inspected_zone == Zone.EXTRA_DECK:
                            ui.button(
                                "→ EMZ",
                                on_click=lambda cid=c.instance_id, pl=self.inspected_player: self._safe_action(
                                    self.engine.move_card, cid, pl, Zone.EMZ
                                ),
                            ).props("dense outline no-caps size=xs color=accent")
                        if self.inspected_zone != Zone.GY:
                            ui.button(
                                "→ GY",
                                on_click=lambda cid=c.instance_id, pl=self.inspected_player: self._safe_action(
                                    self.engine.move_card, cid, pl, Zone.GY
                                ),
                            ).props("dense outline no-caps size=xs color=white")
                        if self.inspected_zone != Zone.BANISHED:
                            ui.button(
                                "→ Banish",
                                on_click=lambda cid=c.instance_id, pl=self.inspected_player: self._safe_action(
                                    self.engine.move_card, cid, pl, Zone.BANISHED
                                ),
                            ).props("dense outline no-caps size=xs color=white")

    def _render_log_pane(self) -> None:
        with ui.row().classes("w-full items-center justify-between"):
            ui.label("MANUAL PLAYTEST LOG").classes("oy-label")
            ui.button(
                "Clear",
                on_click=lambda: (
                    self.engine.state.log.clear(),
                    self.render_board_workspace.refresh(),
                ),
            ).props("dense outline no-caps size=xs color=white")

        with ui.column().classes("w-full gap-1.5 max-h-[380px] overflow-y-auto"):
            if not self.engine.state.log:
                ui.label("No actions logged yet.").classes("text-xs oy-text-muted p-2")
                return
            for entry in self.engine.state.log[:100]:
                with ui.row().classes(
                    "w-full items-baseline gap-1.5 px-2.5 py-1.5 rounded-lg bg-[#13111f] border border-white/10"
                ):
                    ui.label(entry.turn_label).classes("oy-mono text-[10.5px] font-bold oy-text-accent shrink-0")
                    ui.label(entry.message).classes("text-xs text-white/90")

    def _get_pile_list(self, player: PlayerId, zone: Zone) -> List[CardInstance]:
        board = self.engine.state.players[player]
        if zone == Zone.MAIN_DECK:
            return board.main_deck
        if zone == Zone.EXTRA_DECK:
            return board.extra_deck
        if zone == Zone.GY:
            return board.gy
        if zone == Zone.BANISHED:
            return board.banished
        return []

    def build(self) -> None:
        ui.add_body_html(PLAYTEST_SHORTCUT_JS)

        root = ui.column().classes("w-full max-w-[1520px] gap-2 min-w-0").props('id="oy-playtest-root"')
        root.on("playtest_shortcut", lambda e: self.handle_shortcut((e.args or {}).get("detail", {}).get("key", "")))

        with root:
            with ui.row().classes("w-full items-baseline justify-between flex-wrap gap-2 mb-1"):
                page_header(
                    "Playtest Board",
                    "Manual 2-deck tabletop sandbox (Master Rule 5). Read-only load — never modifies saved .ydk files.",
                )
                ui.label("Manual Sandbox · No Rules Engine").classes(
                    "text-xs font-bold px-3 py-1 rounded-full bg-purple-500/15 text-purple-200 border border-purple-400/40"
                )

            self.render_setup()
            self.render_topbar()
            self.render_board_workspace()

        ui.timer(0.05, self.load_initial_data, once=True)


def playtest_page(
    initial_p1: Optional[str] = None,
    initial_p1_group: Optional[str] = None,
    initial_p2: Optional[str] = None,
    initial_p2_group: Optional[str] = None,
) -> PlaytestPage:
    """Mount the /playtest page inside the standard OpenYuGi layout."""
    page = PlaytestPage(
        initial_p1=initial_p1,
        initial_p1_group=initial_p1_group,
        initial_p2=initial_p2,
        initial_p2_group=initial_p2_group,
    )
    page.build()
    return page
