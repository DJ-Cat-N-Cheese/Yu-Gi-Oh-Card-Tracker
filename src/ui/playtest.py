"""Interactive Manual 2-Deck YGOPro-Style Visual Playtest Board UI (/playtest).

Thin NiceGUI presentation layer over pure-Python ``src.services.playtest_engine``
and ``src.services.playtest_view_model``. Never mutates saved ``.ydk`` deck files.
"""

from __future__ import annotations

import json
import logging
from typing import Any, Callable, Dict, Iterable, List, Optional, Tuple

from nicegui import run, ui

from src.core.persistence import persistence
from src.services.image_manager import image_manager
from src.services.playtest_engine import (
    CardInstance,
    PlayerId,
    PlaytestEngine,
    Zone,
)
from src.services.playtest_view_model import (
    card_accessible_label,
    serialize_playtest_state,
)
from src.services.ygo_api import ygo_service
from src.ui.components.playtest_board_assets import (
    PLAYTEST_BOARD_CSS,
    PLAYTEST_BOARD_JS,
)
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
        if requested_group:
            for key, grp, fname in available:
                if grp == requested_group and fname.lower() == target_ydk.lower():
                    return key
        for key, _grp, fname in available:
            if fname.lower() == target_ydk.lower():
                return key
    return available[0][0]


def collect_missing_card_images(
    card_ids: Iterable[int],
    card_lookup: Dict[int, Any],
    image_exists: Callable[[int], bool],
) -> Dict[int, str]:
    """Return ``{image_id: small_image_url}`` for deck cards whose artwork is not cached yet.

    Uses the same image id as the engine (the alt-art image matching the passcode, else the
    first ``card_images`` entry) so the board finds ``/images/{image_id}.jpg`` once downloaded.
    """
    url_map: Dict[int, str] = {}
    for cid in card_ids:
        meta = card_lookup.get(cid)
        images = getattr(meta, "card_images", None) if meta is not None else None
        if not images:
            continue
        # Alternate-artwork passcodes keep their own artwork; otherwise use the first image.
        chosen = next((img for img in images if getattr(img, "id", None) == cid), images[0])
        img_id = getattr(chosen, "id", None)
        url = getattr(chosen, "image_url_small", None)
        if img_id and url and img_id not in url_map and not image_exists(img_id):
            url_map[int(img_id)] = str(url)
    return url_map


def card_tile_accessible_label(card: CardInstance, hide_face: bool = False) -> str:
    """Return a non-leaking title/aria-label for a card tile."""
    return card_accessible_label(card, hide_face=hide_face)


def _extract_event_detail(args: Any) -> Dict[str, Any]:
    """Normalize NiceGUI CustomEvent args whether wrapped in {'detail': ...} or direct."""
    if not isinstance(args, dict):
        return {}
    detail = args.get("detail")
    if isinstance(detail, dict):
        return detail
    return args


class PlaytestPage:
    """Controller for the interactive 2-deck manual visual playtest board."""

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

        self.excavated_cards: List[CardInstance] = []
        self.excavated_player: Optional[PlayerId] = None
        self.counter_type_input: str = "generic"

        self.api_card_map: Dict[int, Any] = {}
        self.last_serialized_state: Optional[Dict[str, Any]] = None
        self.decks_loaded: bool = False

    async def load_initial_data(self) -> None:
        """Load available decks and local card metadata without blocking the UI loop."""
        self.available_decks = await run.io_bound(_list_all_decks_sync)
        self.decks_loaded = True

        try:
            cards = await ygo_service.load_card_database()
            # The shared ID index also maps alternate-artwork passcodes to their card,
            # so decks using alt-art IDs show the real name, stats and text.
            index = ygo_service.get_card_index() if cards else {}
            self.api_card_map = dict(index) if index else {c.id: c for c in (cards or [])}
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

        try:
            self.engine.start_duel(
                p1_deck,
                p2_deck,
                seed=seed,
                starting_lp=8000,
                opening_hand=5,
                first_player=self.first_player,
                card_metadata=self.api_card_map,
            )
        except (ValueError, TypeError) as exc:
            ui.notify(f"Could not start the duel: {exc}", type="negative")
            return
        self.duel_started = True
        self.selected_id = None
        self._clear_excavated()
        self.refresh_all()

        card_ids = set(p1_deck.main) | set(p1_deck.extra)
        if p2_deck is not None:
            card_ids |= set(p2_deck.main) | set(p2_deck.extra)
        await self.ensure_card_images(card_ids)

    async def ensure_card_images(self, card_ids: Iterable[int]) -> int:
        """Download missing small artwork for the duel's cards, then re-render the board.

        The board only shows art that is cached under ``data/images``; without this step
        most cards fell back to the procedural frame. Failures are logged, never raised.
        """
        url_map = collect_missing_card_images(card_ids, self.api_card_map, image_manager.image_exists)
        if not url_map:
            return 0
        try:
            await image_manager.download_batch(url_map, concurrency=8)
        except Exception as exc:  # network errors must never break the board
            logger.warning("Playtest board could not download card images: %s", exc)
            return 0
        try:
            self.refresh_all()
        except Exception as exc:  # client may have navigated away meanwhile
            logger.debug("Playtest board refresh after image download skipped: %s", exc)
        return len(url_map)

    def build_view_payload(self) -> Dict[str, Any]:
        """Build the JSON-ready visual board state for the client renderer."""
        return serialize_playtest_state(
            self.engine,
            card_lookup=self.api_card_map,
            perspective=self.perspective,
            selected_id=self.selected_id,
            excavated_player=self.excavated_player,
            excavated_cards=self.excavated_cards,
        )

    def refresh_all(self) -> None:
        if not self.duel_started:
            return
        payload = self.build_view_payload()
        self.last_serialized_state = payload
        encoded = json.dumps(payload, separators=(",", ":"))
        ui.run_javascript(f"window.OpenYuGiPlaytest && window.OpenYuGiPlaytest.render({encoded});")

    # ------------------------------------------------------------------
    # Action wrappers & client event dispatcher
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
        except (ValueError, KeyError) as exc:
            ui.notify(str(exc).strip("'\""), type="warning")
            return False
        if fn in (self.engine.shuffle_deck, self.engine.reset_duel, self.engine.start_duel, self.engine.new_hand):
            self._clear_excavated()
        elif self.excavated_cards and self.excavated_player is not None:
            moved_id = args[0] if (fn in (self.engine.move_card, self.engine.play) and args) else None
            deck_ids = {c.instance_id for c in self.engine.state.players[self.excavated_player].main_deck}
            self.excavated_cards = [
                c for c in self.excavated_cards
                if c.instance_id != moved_id and c.instance_id in deck_ids
            ]
            if not self.excavated_cards:
                self.excavated_player = None
        self.refresh_all()
        return True

    def excavate_top(self, player: PlayerId, count: int = 3) -> None:
        cards = self.engine.excavate(player, count)
        self.excavated_cards = cards
        self.excavated_player = player
        self.refresh_all()

    def reset_duel(self) -> None:
        if not self.duel_started:
            return
        self.selected_id = None
        self._safe_action(self.engine.reset_duel, True)

    def handle_board_action(self, payload: Dict[str, Any]) -> bool:
        """Dispatch a visual tabletop client action; malformed payloads are rejected, never raised."""
        if not self.duel_started or not isinstance(payload, dict):
            return False
        try:
            return self._dispatch_board_action(payload)
        except (TypeError, ValueError, KeyError) as exc:
            logger.warning("Playtest board rejected action %r: %s", payload.get("action"), exc)
            ui.notify(f"Action not possible: {exc}", type="warning")
            return False

    def _dispatch_board_action(self, payload: Dict[str, Any]) -> bool:
        action = str(payload.get("action") or "").strip().lower()
        if not action:
            return False

        if action == "select_card":
            cid = payload.get("instance_id")
            self.selected_id = str(cid) if cid else None
            return True

        if action == "play":
            cid = payload.get("instance_id")
            verb = payload.get("verb")
            if not cid or not verb:
                return False
            slot_val = payload.get("target_slot")
            ok = self._safe_action(
                self.engine.play,
                str(cid),
                str(verb),
                target_slot=int(slot_val) if slot_val is not None else None,
                target_zone=payload.get("target_zone") or None,
                target_player=payload.get("target_player") or None,
            )
            return ok

        if action == "attack":
            cid = payload.get("instance_id")
            if not cid:
                return False
            target = payload.get("target_id")
            return self._safe_action(self.engine.declare_attack, str(cid), str(target) if target else None)

        if action == "new_hand":
            player = str(payload.get("player") or "p1")
            return self._safe_action(self.engine.new_hand, player, int(payload.get("size") or 5))

        if action == "reset_duel":
            self.reset_duel()
            return True

        if action == "move":
            cid = payload.get("instance_id")
            tz = payload.get("target_zone")
            if not cid or not tz:
                return False
            card = self.engine.find_card(str(cid))
            if card is None:
                return False
            tp = payload.get("target_player")
            if str(tz).upper() == "EMZ":
                tp = card.controller
            elif not tp:
                tp = card.owner
            slot_val = payload.get("target_slot")
            target_slot = int(slot_val) if slot_val is not None else None
            position = payload.get("position") or None
            face_down = payload.get("face_down")
            deck_pos = payload.get("deck_position") or "top"
            ok = self._safe_action(
                self.engine.move_card,
                str(cid),
                str(tp),
                str(tz),
                target_slot=target_slot,
                position=position,
                face_down=face_down,
                deck_position="bottom" if deck_pos == "bottom" else "top",
            )
            if ok and str(tz).upper() in ("GY", "BANISHED", "MAIN_DECK", "EXTRA_DECK"):
                if self.selected_id == str(cid):
                    self.selected_id = None
            return ok

        if action == "draw":
            player = str(payload.get("player") or "p1")
            count = int(payload.get("count") or 1)
            return self._safe_action(self.engine.draw, player, count)

        if action == "mill":
            player = str(payload.get("player") or "p1")
            count = int(payload.get("count") or 1)
            return self._safe_action(self.engine.mill, player, count)

        if action == "shuffle":
            player = str(payload.get("player") or "p1")
            return self._safe_action(self.engine.shuffle_deck, player)

        if action == "excavate":
            player: PlayerId = "p2" if str(payload.get("player")) == "p2" else "p1"
            count = int(payload.get("count") or 3)
            self.excavate_top(player, count)
            return True

        if action == "mark_searched":
            player = str(payload.get("player") or "p1")
            self.engine.mark_deck_searched(player)
            return True

        if action == "set_phase":
            phase = payload.get("phase")
            if not phase:
                return False
            return self._safe_action(self.engine.set_phase, str(phase))

        if action == "next_phase":
            return self._safe_action(self.engine.next_phase)

        if action == "next_turn":
            return self._safe_action(self.engine.next_turn)

        if action == "adjust_lp":
            player = str(payload.get("player") or "p1")
            delta = int(payload.get("delta") or 0)
            mode = str(payload.get("mode") or "delta")
            if mode not in ("delta", "set", "halve"):
                return False
            if mode == "delta" and delta == 0:
                return False
            return self._safe_action(self.engine.adjust_lp, player, delta, mode)

        if action == "toggle_face_down":
            cid = payload.get("instance_id")
            if not cid:
                return False
            return self._safe_action(self.engine.toggle_face_down, str(cid))

        if action == "toggle_battle_position":
            cid = payload.get("instance_id")
            if not cid:
                return False
            return self._safe_action(self.engine.toggle_battle_position, str(cid))

        if action == "set_position":
            cid = payload.get("instance_id")
            pos = payload.get("position")
            if not cid or not pos:
                return False
            return self._safe_action(self.engine.set_position, str(cid), str(pos))

        if action == "attach_material":
            src = payload.get("source_id")
            tgt = payload.get("target_xyz_id")
            if not src or not tgt:
                return False
            return self._safe_action(self.engine.attach_material, str(src), str(tgt))

        if action == "detach_material":
            mat = payload.get("material_id")
            tz = payload.get("target_zone") or Zone.GY
            if not mat:
                return False
            return self._safe_action(self.engine.detach_material, str(mat), tz)

        if action == "adjust_counters":
            cid = payload.get("instance_id")
            delta = int(payload.get("delta") or 1)
            ctype = str(payload.get("counter_type") or self.counter_type_input)
            if not cid:
                return False
            return self._safe_action(self.engine.adjust_counters, str(cid), ctype, delta)

        if action == "spawn_token":
            player = str(payload.get("player") or "p1")
            name = str(payload.get("name") or "Token")
            atk = int(payload.get("atk") or 0)
            def_ = int(payload.get("def_") or 0)
            return self._safe_action(self.engine.spawn_token, player, None, name, atk, def_)

        if action == "remove_token":
            cid = payload.get("instance_id")
            if not cid:
                return False
            if self.selected_id == str(cid):
                self.selected_id = None
            return self._safe_action(self.engine.remove_token, str(cid))

        if action == "flip_coin":
            return self._safe_action(self.engine.flip_coin)

        if action == "roll_die":
            return self._safe_action(self.engine.roll_die)

        if action == "undo":
            return self._do_undo()

        if action == "redo":
            return self._do_redo()

        if action == "clear_log":
            self.engine.state.log.clear()
            self.refresh_all()
            return True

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
            verb = {"g": "to_gy", "b": "banish", "h": "to_hand"}.get(key)
            if key == "f":
                self._safe_action(self.engine.toggle_face_down, self.selected_id)
            elif key == "p":
                self._safe_action(self.engine.play, self.selected_id, "change_position")
            elif verb:
                cid = self.selected_id
                if key != "h":
                    self.selected_id = None
                self._safe_action(self.engine.play, cid, verb)

    # ------------------------------------------------------------------
    # UI Builders
    # ------------------------------------------------------------------

    def _set_perspective(self, value: str) -> None:
        self.perspective = value if value in ("both", "p1", "p2") else "both"
        self.refresh_all()

    @ui.refreshable
    def render_setup(self) -> None:
        with ui.card().classes("w-full px-3 py-1.5"):
            if not self.decks_loaded:
                with ui.row().classes("w-full items-center gap-2 py-2"):
                    ui.spinner(size="sm")
                    ui.label("Loading saved decks…").classes("text-sm oy-text-muted")
                return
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

            with ui.row().classes("w-full items-center gap-2 flex-wrap"):
                ui.select(
                    deck_options,
                    value=self.p1_deck_key,
                    label="You (bottom)",
                    with_input=True,
                    on_change=lambda e: setattr(self, "p1_deck_key", e.value),
                ).props("dense outlined dark options-dense").classes("min-w-[200px] max-w-[300px]")

                ui.select(
                    p2_options,
                    value=self.p2_deck_key,
                    label="Opponent (top)",
                    with_input=True,
                    on_change=lambda e: setattr(self, "p2_deck_key", e.value),
                ).props("dense outlined dark options-dense").classes("min-w-[200px] max-w-[300px]")

                ui.select(
                    {"p1": "You go first", "p2": "Opponent goes first"},
                    value=self.first_player,
                    label="Turn order",
                    on_change=lambda e: setattr(self, "first_player", e.value),
                ).props("dense outlined dark options-dense").classes("min-w-[150px]")

                ui.input(
                    label="Seed",
                    value=self.seed_text,
                    placeholder="Random",
                    on_change=lambda e: setattr(self, "seed_text", e.value or ""),
                ).props("dense outlined dark").classes("w-[90px]")

                ui.button(
                    "Start duel",
                    icon="play_arrow",
                    on_click=self.start_duel,
                ).props("dense no-caps color=secondary").classes("btn-accent px-3")

                ui.space()

                ui.select(
                    {
                        "both": "Sandbox (see both hands)",
                        "p1": "Play as P1 (hide P2)",
                        "p2": "Play as P2 (flip board)",
                    },
                    value=self.perspective,
                    label="View",
                    on_change=lambda e: self._set_perspective(e.value),
                ).props("dense outlined dark options-dense").classes("min-w-[190px]")

    def build(self) -> None:
        ui.add_head_html(PLAYTEST_BOARD_CSS)
        ui.add_body_html(PLAYTEST_BOARD_JS)
        ui.add_body_html(PLAYTEST_SHORTCUT_JS)

        root = ui.column().classes("w-full gap-2 min-w-0").props('id="oy-playtest-root"')
        root.on(
            "playtest_shortcut",
            lambda e: self.handle_shortcut(str(_extract_event_detail(e.args).get("key", ""))),
            args=["detail"],
        )
        root.on(
            "playtest_action",
            lambda e: self.handle_board_action(_extract_event_detail(e.args)),
            args=["detail"],
        )

        with root:
            page_header(
                "Playtest Board",
                "Manual duel table: click a card for its actions, hover to preview, click a pile to browse it.",
            )
            self.render_setup()
            ui.element("div").classes("w-full min-w-0").props('id="oy-playtest-board-mount"')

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
