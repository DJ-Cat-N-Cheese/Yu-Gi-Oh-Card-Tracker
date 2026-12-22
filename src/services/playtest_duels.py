"""The running duels of the playtest board. They live in memory only: a restart of OpenYuGi or a day without a move ends them."""

from __future__ import annotations

import secrets
import threading
import time
import zlib
from collections import OrderedDict
from typing import Any, Callable, Dict, List, Optional, Tuple

from src.core import live
from src.services.playtest_engine import CardInstance, PlaytestEngine, PlayerBoard, Zone
from src.services.playtest_view_model import card_action_kind

KEEP_SECONDS = 24 * 3600
PER_OWNER = 3
IN_ALL = 12
UNDO_STEPS = 200
KEYS = 100
MAX_DECK_CARDS = 500
LOG_LINES = 120


class DuelGone(LookupError):
    """There is no such duel (any more)."""


class NotPossible(ValueError):
    """The board does not allow this action now."""


class NotYourStep(NotPossible):
    """The last step was made on another page, or the page has not seen it yet."""


def _seed(text: str) -> int:
    """A number as it is; the same words give the same number on every computer."""
    try:
        return int(text)
    except ValueError:
        return zlib.crc32(text.encode())


class Duel:
    def __init__(self, owner: str, decks: Tuple[Any, Any], setup: Any, card_metadata: Dict[int, Any]) -> None:
        for deck in filter(None, decks):
            if len(deck.main) + len(deck.extra) > MAX_DECK_CARDS:
                raise NotPossible(f"{deck.name} has more than {MAX_DECK_CARDS} cards")
        self.id = secrets.token_urlsafe(9)
        self.owner, self.setup, self.view = owner, setup, setup.view
        self.version = 1
        self.touched = time.time()
        self.lock = threading.Lock()
        self.revealed: Optional[Tuple[str, List[str]]] = None
        self._steps_by: List[Optional[str]] = []  # which page made each step that can be undone
        self._undone_by: List[Optional[str]] = []
        self._keys: "OrderedDict[str, None]" = OrderedDict()
        self._chosen_seed = (setup.seed or "").strip() or None
        self.engine = PlaytestEngine(max_history=UNDO_STEPS)
        self.engine.start_duel(*decks, seed=self._next_seed(), first_player=setup.first, card_metadata=card_metadata)

    def _next_seed(self) -> int:
        return _seed(self._chosen_seed) if self._chosen_seed else secrets.randbelow(10**6)

    def act(self, what: Any, key: Optional[str] = None, *, page: Optional[str] = None, seen: Optional[int] = None) -> None:
        """Do one action of ``models_playtest.DuelAction``. Call it under ``lock``. A known key does nothing.

        ``page``: Undo and Redo take only steps of this page, or the step the page has ``seen`` (a version) and asked for."""
        self.touched = time.time()
        if key and key in self._keys:
            return
        if what.action in ("undo", "redo"):
            steps = self._steps_by if what.action == "undo" else self._undone_by
            if steps and (seen != self.version if seen is not None else page is not None and steps[-1] not in (None, page)):
                raise NotYourStep("The last step came from another device")
        before, top = len(self.engine._undo_stack), self.engine._undo_stack[-1:]
        try:
            self._do(what)
        except (ValueError, KeyError) as exc:
            raise NotPossible(self._why_not(exc, what)) from None
        if what.action == "undo":
            self._undone_by.append(self._steps_by.pop())
        elif what.action == "redo":
            self._steps_by.append(self._undone_by.pop())
        elif len(self.engine._undo_stack) != before or self.engine._undo_stack[-1:] != top:
            self._steps_by = [*self._steps_by, page][-len(self.engine._undo_stack):]
            self._undone_by.clear()
        self.version += 1
        live.publish(f"playtest:{self.id}", "changed", {"version": self.version})
        if key:
            self._keys[key] = None
            if len(self._keys) > KEYS:
                self._keys.popitem(last=False)

    def _why_not(self, exc: Exception, a: Any) -> str:
        if isinstance(exc, KeyError):
            return "This card is not there any more"
        card = self.engine.find_card(getattr(a, "card", None) or "")
        if card is not None and self._hides(card, card.zone in (Zone.HAND, Zone.EXTRA_DECK) or (
                card.zone == Zone.MAIN_DECK and not self._is_revealed(card.controller, card))):
            return "This card cannot do that"  # not what card it is
        return str(exc)

    def _hides(self, card: CardInstance, private: bool) -> bool:
        return self.view != "both" and card.controller != self.view and (private or card.face_down)

    def _do(self, a: Any) -> None:
        engine, name = self.engine, a.action
        if name == "set_view":
            self.view = a.view
            return
        if name in ("undo", "redo"):
            if not getattr(engine, name)():
                raise ValueError(f"There is nothing to {name}")
            self.revealed = None
            return
        if name == "excavate":
            self.revealed = (a.player, [card.instance_id for card in engine.excavate(a.player, a.count)])
            return
        actions: Dict[str, Callable[[], Any]] = {
            "play": lambda: engine.play(a.card, a.verb, target_slot=a.slot, target_zone=a.zone, target_player=a.player),
            "move": lambda: self._move(a),
            "attack": lambda: engine.declare_attack(a.card, a.target),
            "draw": lambda: engine.draw(a.player, a.count),
            "mill": lambda: engine.mill(a.player, a.count),
            "new_hand": lambda: engine.new_hand(a.player, a.size),
            "shuffle": lambda: engine.shuffle_deck(a.player),
            "mark_searched": lambda: engine.mark_deck_searched(a.player),
            "set_phase": lambda: engine.set_phase(a.phase),
            "next_phase": engine.next_phase,
            "next_turn": engine.next_turn,
            "adjust_lp": lambda: engine.adjust_lp(a.player, a.amount, a.mode),
            "toggle_face_down": lambda: engine.toggle_face_down(a.card),
            "toggle_battle_position": lambda: engine.toggle_battle_position(a.card),
            "set_position": lambda: engine.set_position(a.card, a.position),
            "attach_material": lambda: engine.attach_material(a.card, a.to),
            "detach_material": lambda: engine.detach_material(a.card, a.zone),
            "adjust_counters": lambda: engine.adjust_counters(a.card, a.kind, a.by),
            "spawn_token": lambda: engine.spawn_token(a.player, a.slot, a.name, a.atk, a.defense),
            "remove_token": lambda: engine.remove_token(a.card),
            "flip_coin": engine.flip_coin,
            "roll_die": engine.roll_die,
            "reset_duel": lambda: engine.reset_duel(seed=self._next_seed()),
            "clear_log": lambda: engine.state.log.clear(),
        }
        actions[name]()
        if self.revealed:
            player, cards = self.revealed
            there = {card.instance_id for card in engine.state.players[player].main_deck}
            cards = [card for card in cards if card in there and card != getattr(a, "card", None)]
            self.revealed = (player, cards) if cards and name not in ("shuffle", "new_hand", "reset_duel") else None

    def _move(self, a: Any) -> None:
        card = self.engine.find_card(a.card)
        if card is None:
            raise KeyError(a.card)
        # Both extra monster zones belong to nobody, so a card keeps its side there.
        player = card.controller if a.zone == "EMZ" else a.player or card.owner
        self.engine.move_card(a.card, player, a.zone, target_slot=a.slot, position=a.position, face_down=a.face_down,
                              deck_position="bottom" if a.bottom else "top")

    def show(self) -> Dict[str, Any]:
        """The board as ``view`` may see it, in the shape of ``models_playtest.Duel``. Call it under ``lock``."""
        state, view = self.engine.state, self.view
        viewer = None if view == "both" else view

        def card(c: Optional[CardInstance], private: bool = False) -> Optional[Dict[str, Any]]:
            if c is None:
                return None
            hidden = self._hides(c, private)
            return {
                "id": c.instance_id, "card_id": None if hidden or c.is_token else c.card_id, "name": None if hidden else c.name,
                "kind": "hidden" if hidden else card_action_kind(c), "zone": c.zone.value, "slot": c.slot_index, "owner": c.owner,
                "controller": c.controller, "face_down": c.face_down, "defense_position": c.zone in (Zone.MMZ, Zone.EMZ) and c.is_defense,
                "pendulum": c.is_pendulum and not hidden, "atk": None if hidden else c.atk, "defense": None if hidden else c.def_,
                "counters": dict(c.counters), "materials": [card(material) for material in c.attached_xyz],
            }

        def side(player: str, board: PlayerBoard, empty: bool) -> Dict[str, Any]:
            return {
                "deck_name": None if empty else board.deck_name, "lp": board.lp, "searched": board.deck_searched,
                "hand": [card(c, True) for c in board.hand], "monsters": [card(c) for c in board.mmz], "spells": [card(c) for c in board.stz],
                "field": card(board.field_zone),
                "deck": [card(c, not self._is_revealed(player, c)) for c in board.main_deck], "extra": [card(c, True) for c in board.extra_deck],
                "grave": [card(c) for c in board.gy], "banished": [card(c) for c in board.banished],
            }

        return {
            "id": self.id, "version": self.version, "setup": self.setup.model_dump(), "seed": str(state.seed), "view": view, "turn": state.turn,
            "active": state.active_player, "phase": state.phase.value, "can_undo": self.engine.can_undo, "can_redo": self.engine.can_redo,
            "coin": state.last_coin, "die": state.last_die, "extra_zones": [card(c) for c in state.emz],
            "p1": side("p1", state.players["p1"], False), "p2": side("p2", state.players["p2"], state.is_solo),
            "revealed": {"player": self.revealed[0], "cards": self.revealed[1]} if self.revealed else None,
            "log": [{"turn": entry.turn, "phase": entry.phase.value, "text": entry.message_for(viewer), "player": entry.actor}
                    for entry in state.log[:LOG_LINES]],
        }

    def _is_revealed(self, player: str, card: CardInstance) -> bool:
        return self.revealed is not None and self.revealed[0] == player and card.instance_id in self.revealed[1]


class DuelStore:
    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._duels: Dict[str, Duel] = {}

    def add(self, duel: Duel) -> Duel:
        with self._lock:
            self._duels[duel.id] = duel
            self._forget_old()
            newest = sorted(self._duels.values(), key=lambda one: one.touched, reverse=True)
            own = [one for one in newest if one.owner == duel.owner]
            for one in own[PER_OWNER:] + newest[IN_ALL:]:
                self._duels.pop(one.id, None)
        return duel

    def get(self, duel_id: str, owner: str) -> Duel:
        with self._lock:
            self._forget_old()
            duel = self._duels.get(duel_id)
        if duel is None or duel.owner != owner:
            raise DuelGone(duel_id)
        return duel

    def of(self, owner: str) -> List[Duel]:
        with self._lock:
            self._forget_old()
            return sorted((duel for duel in self._duels.values() if duel.owner == owner), key=lambda duel: duel.touched, reverse=True)

    def remove(self, duel_id: str, owner: str) -> None:
        self.get(duel_id, owner)
        with self._lock:
            self._duels.pop(duel_id, None)

    def _forget_old(self) -> None:
        limit = time.time() - KEEP_SECONDS
        for duel_id in [duel.id for duel in self._duels.values() if duel.touched < limit]:
            del self._duels[duel_id]


duels = DuelStore()
