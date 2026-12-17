"""Pure-Python Manual 2-Deck YGOPro-Style Tabletop Playtest Engine.

Zero UI (NiceGUI) or CV/ML dependencies so it runs cleanly in lightweight CI
and unit tests. Performs explicit manual tabletop actions with no automated
rules enforcement and never mutates source Deck models.
"""

from __future__ import annotations

import copy
import random
from dataclasses import dataclass, field
from enum import Enum
from typing import Any, Dict, Iterable, List, Literal, Optional, Sequence, Tuple, Union

PlayerId = Literal["p1", "p2"]


class Zone(str, Enum):
    MAIN_DECK = "MAIN_DECK"
    EXTRA_DECK = "EXTRA_DECK"
    HAND = "HAND"
    MMZ = "MMZ"
    STZ = "STZ"
    FIELD_ZONE = "FIELD_ZONE"
    GY = "GY"
    BANISHED = "BANISHED"
    EMZ = "EMZ"
    XYZ_MATERIAL = "XYZ_MATERIAL"


class Position(str, Enum):
    ATK = "ATK"
    DEF = "DEF"
    FACE_DOWN_ATK = "FACE_DOWN_ATK"
    FACE_DOWN_DEF = "FACE_DOWN_DEF"
    FACE_DOWN_ST = "FACE_DOWN_ST"


class Phase(str, Enum):
    DP = "DP"
    SP = "SP"
    MP1 = "MP1"
    BP = "BP"
    MP2 = "MP2"
    EP = "EP"


PHASE_ORDER: Tuple[Phase, ...] = (
    Phase.DP,
    Phase.SP,
    Phase.MP1,
    Phase.BP,
    Phase.MP2,
    Phase.EP,
)

FIELD_ZONES = frozenset({Zone.MMZ, Zone.STZ, Zone.FIELD_ZONE, Zone.EMZ})
OFF_FIELD_ZONES = frozenset({
    Zone.HAND,
    Zone.GY,
    Zone.BANISHED,
    Zone.MAIN_DECK,
    Zone.EXTRA_DECK,
})
FACE_DOWN_POSITIONS = frozenset({
    Position.FACE_DOWN_ATK,
    Position.FACE_DOWN_DEF,
    Position.FACE_DOWN_ST,
})

_ZONE_ALIASES: Dict[str, Zone] = {
    "main_deck": Zone.MAIN_DECK,
    "main": Zone.MAIN_DECK,
    "deck": Zone.MAIN_DECK,
    "extra_deck": Zone.EXTRA_DECK,
    "extra": Zone.EXTRA_DECK,
    "hand": Zone.HAND,
    "mmz": Zone.MMZ,
    "monster": Zone.MMZ,
    "stz": Zone.STZ,
    "st": Zone.STZ,
    "spell_trap": Zone.STZ,
    "field_zone": Zone.FIELD_ZONE,
    "field": Zone.FIELD_ZONE,
    "gy": Zone.GY,
    "graveyard": Zone.GY,
    "banished": Zone.BANISHED,
    "banish": Zone.BANISHED,
    "emz": Zone.EMZ,
    "xyz_material": Zone.XYZ_MATERIAL,
}


def normalize_player(player: str) -> PlayerId:
    p = str(player).strip().lower()
    if p in ("p1", "player1", "1"):
        return "p1"
    if p in ("p2", "player2", "2"):
        return "p2"
    raise ValueError(f"Invalid player id: {player!r} (expected 'p1' or 'p2')")


def normalize_zone(zone: Union[Zone, str]) -> Zone:
    if isinstance(zone, Zone):
        return zone
    key = str(zone).strip().lower().replace("-", "_")
    if key in _ZONE_ALIASES:
        return _ZONE_ALIASES[key]
    raise ValueError(f"Invalid zone: {zone!r}")


def normalize_position(position: Union[Position, str]) -> Position:
    if isinstance(position, Position):
        return position
    key = str(position).strip().upper().replace("-", "_")
    try:
        return Position(key)
    except ValueError as exc:
        raise ValueError(f"Invalid position: {position!r}") from exc


def normalize_phase(phase: Union[Phase, str]) -> Phase:
    if isinstance(phase, Phase):
        return phase
    key = str(phase).strip().upper()
    try:
        return Phase(key)
    except ValueError as exc:
        raise ValueError(f"Invalid phase: {phase!r}") from exc


def classify_card_type(api_type: Optional[str], frame_type: Optional[str] = None) -> str:
    """Map YGO API card type / frameType to a compact visual category."""
    ft = (frame_type or "").lower()
    t = (api_type or "").lower()
    if "token" in ft or "token" in t:
        return "token"
    if "spell" in ft or "spell" in t:
        return "spell"
    if "trap" in ft or "trap" in t:
        return "trap"
    if "xyz" in ft or "xyz" in t:
        return "xyz"
    if "fusion" in ft or "fusion" in t:
        return "fusion"
    if "synchro" in ft or "synchro" in t:
        return "synchro"
    if "link" in ft or "link" in t:
        return "link"
    return "monster"


@dataclass
class CardInstance:
    instance_id: str
    card_id: int
    name: str
    owner: PlayerId
    controller: PlayerId
    zone: Zone
    slot_index: Optional[int] = None
    position: Position = Position.ATK
    face_down: bool = False
    counters: Dict[str, int] = field(default_factory=dict)
    is_token: bool = False
    attached_xyz: List["CardInstance"] = field(default_factory=list)
    card_type: str = "monster"
    atk: Optional[int] = None
    def_: Optional[int] = None
    image_id: Optional[int] = None

    @property
    def total_counters(self) -> int:
        return sum(self.counters.values())

    @property
    def is_defense(self) -> bool:
        return self.position in (Position.DEF, Position.FACE_DOWN_DEF)


@dataclass
class ActionLogEntry:
    turn: int
    phase: Phase
    message: str
    actor: Optional[PlayerId] = None

    @property
    def turn_label(self) -> str:
        return f"T{self.turn} {self.phase.value}"


@dataclass
class PlayerBoard:
    player_id: PlayerId
    deck_name: str = "Empty"
    lp: int = 8000
    main_deck: List[CardInstance] = field(default_factory=list)
    extra_deck: List[CardInstance] = field(default_factory=list)
    hand: List[CardInstance] = field(default_factory=list)
    mmz: List[Optional[CardInstance]] = field(default_factory=lambda: [None] * 5)
    stz: List[Optional[CardInstance]] = field(default_factory=lambda: [None] * 5)
    field_zone: Optional[CardInstance] = None
    gy: List[CardInstance] = field(default_factory=list)
    banished: List[CardInstance] = field(default_factory=list)
    deck_searched: bool = False


@dataclass
class PlaytestState:
    turn: int = 1
    active_player: PlayerId = "p1"
    phase: Phase = Phase.DP
    emz: List[Optional[CardInstance]] = field(default_factory=lambda: [None, None])
    players: Dict[PlayerId, PlayerBoard] = field(default_factory=lambda: {
        "p1": PlayerBoard(player_id="p1"),
        "p2": PlayerBoard(player_id="p2"),
    })
    log: List[ActionLogEntry] = field(default_factory=list)
    last_coin: Optional[Literal["HEADS", "TAILS"]] = None
    last_die: Optional[int] = None
    next_instance_seq: int = 1
    is_solo: bool = False


@dataclass(frozen=True)
class _DeckSnapshot:
    name: str
    main: Tuple[int, ...]
    extra: Tuple[int, ...]


def _extract_deck_snapshot(deck: Any) -> Optional[_DeckSnapshot]:
    """Read a Deck model or dict into an immutable snapshot without mutating it."""
    if deck is None:
        return None
    if isinstance(deck, dict):
        name = str(deck.get("name", "Deck"))
        main = tuple(int(cid) for cid in deck.get("main", []))
        extra = tuple(int(cid) for cid in deck.get("extra", []))
        return _DeckSnapshot(name=name, main=main, extra=extra)
    name = str(getattr(deck, "name", "Deck"))
    main = tuple(int(cid) for cid in getattr(deck, "main", []))
    extra = tuple(int(cid) for cid in getattr(deck, "extra", []))
    return _DeckSnapshot(name=name, main=main, extra=extra)


def _extract_card_meta(card_id: int, card_metadata: Optional[Dict[int, Any]]) -> Dict[str, Any]:
    """Resolve optional metadata from an ApiCard or dict without mutating it."""
    if not card_metadata or card_id not in card_metadata:
        return {
            "name": f"Card #{card_id}",
            "card_type": "monster",
            "atk": None,
            "def_": None,
            "image_id": card_id,
        }
    meta = card_metadata[card_id]
    if isinstance(meta, dict):
        name = str(meta.get("name", f"Card #{card_id}"))
        card_type = meta.get("card_type") or classify_card_type(meta.get("type"), meta.get("frameType"))
        atk = meta.get("atk")
        def_ = meta.get("def_", meta.get("def"))
        image_id = meta.get("image_id", card_id)
        return {
            "name": name,
            "card_type": card_type,
            "atk": atk,
            "def_": def_,
            "image_id": image_id,
        }
    # Duck-typed ApiCard
    name = str(getattr(meta, "name", f"Card #{card_id}"))
    api_type = getattr(meta, "type", None)
    frame_type = getattr(meta, "frameType", None)
    card_type = classify_card_type(api_type, frame_type)
    atk = getattr(meta, "atk", None)
    def_ = getattr(meta, "def_", None)
    get_img = getattr(meta, "get_best_image_id", None)
    image_id = get_img() if callable(get_img) else card_id
    return {
        "name": name,
        "card_type": card_type,
        "atk": atk,
        "def_": def_,
        "image_id": image_id,
    }


class PlaytestEngine:
    """Deterministic, pure-Python manual tabletop sandbox engine."""

    def __init__(self, max_history: int = 200) -> None:
        self.max_history = max(1, int(max_history))
        self.state: PlaytestState = PlaytestState()
        self._rng: random.Random = random.Random()
        self._undo_stack: List[Tuple[PlaytestState, Any]] = []
        self._redo_stack: List[Tuple[PlaytestState, Any]] = []

        self._initial_p1: Optional[_DeckSnapshot] = None
        self._initial_p2: Optional[_DeckSnapshot] = None
        self._initial_seed: Optional[int] = None
        self._initial_lp: int = 8000
        self._initial_opening_hand: int = 5
        self._initial_first_player: PlayerId = "p1"
        self._card_metadata: Dict[int, Dict[str, Any]] = {}

    @property
    def can_undo(self) -> bool:
        return len(self._undo_stack) > 0

    @property
    def can_redo(self) -> bool:
        return len(self._redo_stack) > 0

    def _push_undo(self) -> None:
        self._undo_stack.append((copy.deepcopy(self.state), self._rng.getstate()))
        if len(self._undo_stack) > self.max_history:
            self._undo_stack.pop(0)
        self._redo_stack.clear()

    def _log(self, message: str, actor: Optional[PlayerId] = None) -> None:
        self.state.log.insert(
            0,
            ActionLogEntry(
                turn=self.state.turn,
                phase=self.state.phase,
                message=message,
                actor=actor,
            ),
        )
        if len(self.state.log) > 250:
            self.state.log.pop()

    def _next_instance_id(self) -> str:
        iid = f"c{self.state.next_instance_seq}"
        self.state.next_instance_seq += 1
        return iid

    def _make_card_instance(
        self,
        card_id: int,
        owner: PlayerId,
        zone: Zone,
    ) -> CardInstance:
        meta = self._card_metadata.get(card_id) or {
            "name": f"Card #{card_id}",
            "card_type": "monster",
            "atk": None,
            "def_": None,
            "image_id": card_id,
        }
        return CardInstance(
            instance_id=self._next_instance_id(),
            card_id=card_id,
            name=meta["name"],
            owner=owner,
            controller=owner,
            zone=zone,
            slot_index=None,
            position=Position.ATK,
            face_down=False,
            counters={},
            is_token=False,
            attached_xyz=[],
            card_type=meta["card_type"],
            atk=meta["atk"],
            def_=meta["def_"],
            image_id=meta["image_id"],
        )

    def _populate_board(
        self,
        player: PlayerId,
        snap: Optional[_DeckSnapshot],
        starting_lp: int,
        opening_hand: int,
        reshuffle: bool,
    ) -> PlayerBoard:
        if snap is None:
            return PlayerBoard(
                player_id=player,
                deck_name="Solo / Goldfish (Empty)",
                lp=starting_lp,
            )
        board = PlayerBoard(
            player_id=player,
            deck_name=snap.name,
            lp=starting_lp,
        )
        board.main_deck = [
            self._make_card_instance(cid, owner=player, zone=Zone.MAIN_DECK)
            for cid in snap.main
        ]
        board.extra_deck = [
            self._make_card_instance(cid, owner=player, zone=Zone.EXTRA_DECK)
            for cid in snap.extra
        ]
        if reshuffle and len(board.main_deck) > 1:
            self._rng.shuffle(board.main_deck)

        draw_count = min(max(0, opening_hand), len(board.main_deck))
        for _ in range(draw_count):
            card = board.main_deck.pop(0)
            card.zone = Zone.HAND
            card.slot_index = None
            board.hand.append(card)
        return board

    def start_duel(
        self,
        p1_deck: Any,
        p2_deck: Any = None,
        seed: Optional[int] = None,
        starting_lp: int = 8000,
        opening_hand: int = 5,
        first_player: str = "p1",
        card_metadata: Optional[Dict[int, Any]] = None,
        reshuffle: bool = True,
    ) -> PlaytestState:
        """Initialize a fresh duel from read-only snapshots of source Deck objects."""
        p1_snap = _extract_deck_snapshot(p1_deck)
        if p1_snap is None:
            raise ValueError("p1_deck is required to start a duel")
        p2_snap = _extract_deck_snapshot(p2_deck)
        first = normalize_player(first_player)

        # Cache compact metadata copies for all referenced card IDs
        referenced_ids = set(p1_snap.main) | set(p1_snap.extra)
        if p2_snap is not None:
            referenced_ids |= set(p2_snap.main) | set(p2_snap.extra)
        self._card_metadata = {
            cid: _extract_card_meta(cid, card_metadata)
            for cid in referenced_ids
        }

        self._initial_p1 = p1_snap
        self._initial_p2 = p2_snap
        self._initial_seed = seed
        self._initial_lp = max(0, int(starting_lp))
        self._initial_opening_hand = max(0, int(opening_hand))
        self._initial_first_player = first

        self._rng = random.Random(seed)
        self._undo_stack.clear()
        self._redo_stack.clear()

        self.state = PlaytestState(
            turn=1,
            active_player=first,
            phase=Phase.DP,
            emz=[None, None],
            next_instance_seq=1,
            is_solo=(p2_snap is None),
        )
        self.state.players["p1"] = self._populate_board(
            "p1", p1_snap, self._initial_lp, self._initial_opening_hand, reshuffle=reshuffle
        )
        self.state.players["p2"] = self._populate_board(
            "p2", p2_snap, self._initial_lp, self._initial_opening_hand, reshuffle=reshuffle
        )

        mode_label = "Solo / Goldfish" if self.state.is_solo else f"{p1_snap.name} vs {p2_snap.name}"
        self._log(
            f"Duel started ({mode_label}; {first.upper()} first; {self._initial_lp} LP).",
            actor=first,
        )
        return self.state

    def reset_duel(self, reshuffle: bool = True, seed: Optional[int] = None) -> PlaytestState:
        """Reset the board to initial decks (undoable)."""
        if self._initial_p1 is None:
            raise ValueError("No duel has been started yet")
        self._push_undo()

        effective_seed = seed if seed is not None else self._initial_seed
        if effective_seed is not None:
            self._rng = random.Random(effective_seed)

        self.state = PlaytestState(
            turn=1,
            active_player=self._initial_first_player,
            phase=Phase.DP,
            emz=[None, None],
            next_instance_seq=1,
            is_solo=(self._initial_p2 is None),
        )
        self.state.players["p1"] = self._populate_board(
            "p1",
            self._initial_p1,
            self._initial_lp,
            self._initial_opening_hand,
            reshuffle=reshuffle,
        )
        self.state.players["p2"] = self._populate_board(
            "p2",
            self._initial_p2,
            self._initial_lp,
            self._initial_opening_hand,
            reshuffle=reshuffle,
        )
        self._log(
            f"Duel reset ({'reshuffled' if reshuffle else 'original order'}).",
            actor=self._initial_first_player,
        )
        return self.state

    # ------------------------------------------------------------------
    # Card lookup & internal extraction
    # ------------------------------------------------------------------

    def find_card(self, instance_id: str) -> Optional[CardInstance]:
        """Locate any CardInstance on the board (including Xyz overlay materials)."""
        for slot in self.state.emz:
            if slot is not None:
                if slot.instance_id == instance_id:
                    return slot
                for mat in slot.attached_xyz:
                    if mat.instance_id == instance_id:
                        return mat

        for board in self.state.players.values():
            for zone_list in (board.mmz, board.stz):
                for card in zone_list:
                    if card is not None:
                        if card.instance_id == instance_id:
                            return card
                        for mat in card.attached_xyz:
                            if mat.instance_id == instance_id:
                                return mat
            if board.field_zone is not None:
                if board.field_zone.instance_id == instance_id:
                    return board.field_zone
                for mat in board.field_zone.attached_xyz:
                    if mat.instance_id == instance_id:
                        return mat
            for pile in (
                board.hand,
                board.main_deck,
                board.extra_deck,
                board.gy,
                board.banished,
            ):
                for card in pile:
                    if card.instance_id == instance_id:
                        return card
        return None

    def _find_and_remove_card(self, instance_id: str) -> Tuple[CardInstance, Zone]:
        """Locate and remove a card from its current container, returning (card, old_zone)."""
        for idx, slot in enumerate(self.state.emz):
            if slot is not None:
                if slot.instance_id == instance_id:
                    self.state.emz[idx] = None
                    return slot, Zone.EMZ
                for m_idx, mat in enumerate(slot.attached_xyz):
                    if mat.instance_id == instance_id:
                        return slot.attached_xyz.pop(m_idx), Zone.XYZ_MATERIAL

        for board in self.state.players.values():
            for idx, card in enumerate(board.mmz):
                if card is not None:
                    if card.instance_id == instance_id:
                        board.mmz[idx] = None
                        return card, Zone.MMZ
                    for m_idx, mat in enumerate(card.attached_xyz):
                        if mat.instance_id == instance_id:
                            return card.attached_xyz.pop(m_idx), Zone.XYZ_MATERIAL
            for idx, card in enumerate(board.stz):
                if card is not None:
                    if card.instance_id == instance_id:
                        board.stz[idx] = None
                        return card, Zone.STZ
                    for m_idx, mat in enumerate(card.attached_xyz):
                        if mat.instance_id == instance_id:
                            return card.attached_xyz.pop(m_idx), Zone.XYZ_MATERIAL
            if board.field_zone is not None:
                if board.field_zone.instance_id == instance_id:
                    card = board.field_zone
                    board.field_zone = None
                    return card, Zone.FIELD_ZONE
                for m_idx, mat in enumerate(board.field_zone.attached_xyz):
                    if mat.instance_id == instance_id:
                        return board.field_zone.attached_xyz.pop(m_idx), Zone.XYZ_MATERIAL
            for zone_enum, pile in (
                (Zone.HAND, board.hand),
                (Zone.MAIN_DECK, board.main_deck),
                (Zone.EXTRA_DECK, board.extra_deck),
                (Zone.GY, board.gy),
                (Zone.BANISHED, board.banished),
            ):
                for idx, card in enumerate(pile):
                    if card.instance_id == instance_id:
                        return pile.pop(idx), zone_enum

        raise KeyError(f"Card instance not found: {instance_id!r}")

    def _detach_overlays_to_gy(self, card: CardInstance) -> int:
        """Auto-detach any Xyz overlay materials to their owner's GY."""
        if not card.attached_xyz:
            return 0
        count = len(card.attached_xyz)
        while card.attached_xyz:
            mat = card.attached_xyz.pop()
            mat.controller = mat.owner
            mat.zone = Zone.GY
            mat.slot_index = None
            mat.position = Position.ATK
            mat.face_down = False
            mat.counters.clear()
            self.state.players[mat.owner].gy.insert(0, mat)
        self._log(
            f"Auto-detached {count} Xyz material(s) from {card.name} → GY.",
            actor=card.controller,
        )
        return count

    # ------------------------------------------------------------------
    # Deck actions: draw, mill, shuffle, excavate
    # ------------------------------------------------------------------

    def draw(self, player: str, count: int = 1) -> List[CardInstance]:
        p = normalize_player(player)
        n = max(1, int(count))
        board = self.state.players[p]
        if not board.main_deck:
            self._log(f"{p.upper()} attempted to draw — Deck Out (0 cards remaining).", actor=p)
            return []

        self._push_undo()
        drawn: List[CardInstance] = []
        for _ in range(min(n, len(board.main_deck))):
            card = board.main_deck.pop(0)
            card.zone = Zone.HAND
            card.controller = p
            card.slot_index = None
            card.position = Position.ATK
            card.face_down = False
            board.hand.append(card)
            drawn.append(card)

        if len(drawn) == 1:
            self._log(f"{p.upper()} drew {drawn[0].name}.", actor=p)
        else:
            self._log(f"{p.upper()} drew {len(drawn)} cards.", actor=p)
        return drawn

    def mill(self, player: str, count: int = 1) -> List[CardInstance]:
        p = normalize_player(player)
        n = max(1, int(count))
        board = self.state.players[p]
        if not board.main_deck:
            self._log(f"{p.upper()} attempted to mill — Main Deck empty.", actor=p)
            return []

        self._push_undo()
        milled: List[CardInstance] = []
        for _ in range(min(n, len(board.main_deck))):
            card = board.main_deck.pop(0)
            card.zone = Zone.GY
            card.controller = p
            card.slot_index = None
            card.position = Position.ATK
            card.face_down = False
            board.gy.insert(0, card)
            milled.append(card)

        names = ", ".join(c.name for c in milled)
        self._log(f"{p.upper()} milled {len(milled)} card(s): {names}.", actor=p)
        return milled

    def shuffle_deck(self, player: str) -> None:
        p = normalize_player(player)
        board = self.state.players[p]
        self._push_undo()
        self._rng.shuffle(board.main_deck)
        board.deck_searched = False
        self._log(f"{p.upper()} shuffled Main Deck ({len(board.main_deck)} cards).", actor=p)

    def mark_deck_searched(self, player: str) -> None:
        p = normalize_player(player)
        self.state.players[p].deck_searched = True

    def excavate(self, player: str, count: int = 1) -> List[CardInstance]:
        """Peek the top N cards of player's Main Deck without mutating deck order."""
        p = normalize_player(player)
        n = max(1, int(count))
        board = self.state.players[p]
        peeked = list(board.main_deck[:n])
        if peeked:
            names = ", ".join(c.name for c in peeked)
            self._log(f"{p.upper()} excavated {len(peeked)} card(s): {names}.", actor=p)
        else:
            self._log(f"{p.upper()} excavated 0 cards (Main Deck empty).", actor=p)
        return peeked

    # ------------------------------------------------------------------
    # Card movement & state mutation
    # ------------------------------------------------------------------

    def move_card(
        self,
        instance_id: str,
        target_player: str,
        target_zone: Union[Zone, str],
        target_slot: Optional[int] = None,
        position: Optional[Union[Position, str]] = None,
        face_down: Optional[bool] = None,
        deck_position: Literal["top", "bottom"] = "top",
    ) -> CardInstance:
        """Move any card to any zone with slot occupancy validation and token/Xyz cleanup."""
        tp = normalize_player(target_player)
        tz = normalize_zone(target_zone)
        if tz == Zone.XYZ_MATERIAL:
            raise ValueError("Use attach_material() to attach a card as Xyz material")

        existing = self.find_card(instance_id)
        if existing is None:
            raise KeyError(f"Card instance not found: {instance_id!r}")

        # Validate slot BEFORE mutating state
        resolved_slot: Optional[int] = None
        if tz in (Zone.MMZ, Zone.STZ):
            target_slots = self.state.players[tp].mmz if tz == Zone.MMZ else self.state.players[tp].stz
            if target_slot is None:
                try:
                    resolved_slot = next(i for i, c in enumerate(target_slots) if c is None)
                except StopIteration as exc:
                    raise ValueError(f"No empty {tz.value} slot for {tp.upper()}") from exc
            else:
                if not (0 <= target_slot < 5):
                    raise ValueError(f"{tz.value} slot must be 0..4, got {target_slot}")
                occupant = target_slots[target_slot]
                if occupant is not None and occupant.instance_id != instance_id:
                    raise ValueError(f"{tp.upper()} {tz.value} slot {target_slot} is already occupied")
                resolved_slot = target_slot
        elif tz == Zone.EMZ:
            if target_slot is None:
                try:
                    resolved_slot = next(i for i, c in enumerate(self.state.emz) if c is None)
                except StopIteration as exc:
                    raise ValueError("Both Extra Monster Zones are occupied") from exc
            else:
                if target_slot not in (0, 1):
                    raise ValueError(f"EMZ slot must be 0 or 1, got {target_slot}")
                occupant = self.state.emz[target_slot]
                if occupant is not None and occupant.instance_id != instance_id:
                    raise ValueError(f"EMZ slot {target_slot} is already occupied")
                resolved_slot = target_slot

        resolved_pos: Optional[Position] = normalize_position(position) if position is not None else None

        self._push_undo()
        card, old_zone = self._find_and_remove_card(instance_id)

        # Leaving field cleanup: auto-detach Xyz overlays & clear counters
        leaving_field = old_zone in FIELD_ZONES and tz in OFF_FIELD_ZONES
        if leaving_field:
            self._detach_overlays_to_gy(card)
            card.counters.clear()

        # Token vanish rule: tokens cannot exist off-field
        if card.is_token and tz in OFF_FIELD_ZONES:
            card.zone = tz
            card.slot_index = None
            card.counters.clear()
            self._log(
                f"{tp.upper()} token '{card.name}' vanished on leaving field (→ {tz.value}).",
                actor=tp,
            )
            return card

        # Determine final position & face_down
        if resolved_pos is not None:
            card.position = resolved_pos
            card.face_down = resolved_pos in FACE_DOWN_POSITIONS if face_down is None else bool(face_down)
        elif face_down is not None:
            card.face_down = bool(face_down)
            if card.face_down:
                if tz in (Zone.STZ, Zone.FIELD_ZONE):
                    card.position = Position.FACE_DOWN_ST
                elif tz in (Zone.MMZ, Zone.EMZ):
                    card.position = Position.FACE_DOWN_DEF
                else:
                    card.position = Position.ATK
            else:
                card.position = Position.ATK
        else:
            card.position = Position.ATK
            card.face_down = False

        card.controller = tp
        card.zone = tz
        card.slot_index = resolved_slot

        target_board = self.state.players[tp]
        if tz == Zone.MMZ:
            assert resolved_slot is not None
            target_board.mmz[resolved_slot] = card
            dest_label = f"MMZ {resolved_slot + 1}"
        elif tz == Zone.STZ:
            assert resolved_slot is not None
            target_board.stz[resolved_slot] = card
            dest_label = f"S&T {resolved_slot + 1}"
        elif tz == Zone.EMZ:
            assert resolved_slot is not None
            self.state.emz[resolved_slot] = card
            dest_label = f"EMZ {'Left' if resolved_slot == 0 else 'Right'}"
        elif tz == Zone.FIELD_ZONE:
            if target_board.field_zone is not None and target_board.field_zone.instance_id != card.instance_id:
                old_field = target_board.field_zone
                target_board.field_zone = None
                self._detach_overlays_to_gy(old_field)
                old_field.counters.clear()
                if not old_field.is_token:
                    old_field.controller = old_field.owner
                    old_field.zone = Zone.GY
                    old_field.slot_index = None
                    old_field.position = Position.ATK
                    old_field.face_down = False
                    self.state.players[old_field.owner].gy.insert(0, old_field)
            target_board.field_zone = card
            dest_label = "Field Zone"
        elif tz == Zone.HAND:
            target_board.hand.append(card)
            dest_label = "Hand"
        elif tz == Zone.GY:
            target_board.gy.insert(0, card)
            dest_label = "GY"
        elif tz == Zone.BANISHED:
            target_board.banished.insert(0, card)
            dest_label = "Banished (Face-Down)" if card.face_down else "Banished"
        elif tz == Zone.MAIN_DECK:
            if deck_position == "bottom":
                target_board.main_deck.append(card)
                dest_label = "Deck Bottom"
            else:
                target_board.main_deck.insert(0, card)
                dest_label = "Deck Top"
        elif tz == Zone.EXTRA_DECK:
            target_board.extra_deck.insert(0, card)
            dest_label = "Extra Deck"
        else:  # pragma: no cover
            raise ValueError(f"Unsupported target zone: {tz}")

        self._log(f"{tp.upper()} moved {card.name} → {dest_label}.", actor=tp)
        return card

    def set_position(self, instance_id: str, position: Union[Position, str]) -> CardInstance:
        pos = normalize_position(position)
        card = self.find_card(instance_id)
        if card is None:
            raise KeyError(f"Card instance not found: {instance_id!r}")

        self._push_undo()
        card.position = pos
        card.face_down = pos in FACE_DOWN_POSITIONS
        self._log(
            f"{card.controller.upper()} set {card.name} to {pos.value}.",
            actor=card.controller,
        )
        return card

    def toggle_face_down(self, instance_id: str) -> CardInstance:
        card = self.find_card(instance_id)
        if card is None:
            raise KeyError(f"Card instance not found: {instance_id!r}")

        self._push_undo()
        if card.face_down:
            card.face_down = False
            if card.position == Position.FACE_DOWN_DEF:
                card.position = Position.DEF
            else:
                card.position = Position.ATK
        else:
            card.face_down = True
            if card.zone in (Zone.STZ, Zone.FIELD_ZONE):
                card.position = Position.FACE_DOWN_ST
            elif card.position == Position.DEF:
                card.position = Position.FACE_DOWN_DEF
            else:
                card.position = Position.FACE_DOWN_DEF
        self._log(
            f"{card.controller.upper()} flipped {card.name} {'Face-Down' if card.face_down else 'Face-Up'}.",
            actor=card.controller,
        )
        return card

    def toggle_battle_position(self, instance_id: str) -> CardInstance:
        card = self.find_card(instance_id)
        if card is None:
            raise KeyError(f"Card instance not found: {instance_id!r}")

        self._push_undo()
        if card.is_defense:
            card.position = Position.FACE_DOWN_ATK if card.face_down else Position.ATK
        else:
            card.position = Position.FACE_DOWN_DEF if card.face_down else Position.DEF
        self._log(
            f"{card.controller.upper()} switched {card.name} to {card.position.value}.",
            actor=card.controller,
        )
        return card

    # ------------------------------------------------------------------
    # Xyz Materials
    # ------------------------------------------------------------------

    def attach_material(self, source_id: str, target_xyz_id: str) -> CardInstance:
        if source_id == target_xyz_id:
            raise ValueError("Cannot attach a card to itself")
        source = self.find_card(source_id)
        target = self.find_card(target_xyz_id)
        if source is None:
            raise KeyError(f"Source card not found: {source_id!r}")
        if target is None:
            raise KeyError(f"Target Xyz card not found: {target_xyz_id!r}")
        if source.is_token:
            raise ValueError("Tokens cannot be attached as Xyz materials")
        if target.is_token:
            raise ValueError("Cannot attach Xyz materials to a token")
        if target.zone not in (Zone.MMZ, Zone.EMZ):
            raise ValueError("Target Xyz card must be on the field (MMZ or EMZ)")

        self._push_undo()
        src_card, _ = self._find_and_remove_card(source_id)
        self._detach_overlays_to_gy(src_card)
        src_card.counters.clear()
        src_card.face_down = False
        src_card.position = Position.ATK
        src_card.zone = Zone.XYZ_MATERIAL
        src_card.slot_index = None
        src_card.controller = target.controller

        # Re-fetch target in case state references are inspected
        target_ref = self.find_card(target_xyz_id)
        assert target_ref is not None
        target_ref.attached_xyz.append(src_card)
        self._log(
            f"{target_ref.controller.upper()} attached {src_card.name} as Xyz material under {target_ref.name}.",
            actor=target_ref.controller,
        )
        return src_card

    def detach_material(
        self,
        material_id: str,
        target_zone: Union[Zone, str] = Zone.GY,
        target_player: Optional[str] = None,
    ) -> CardInstance:
        mat = self.find_card(material_id)
        if mat is None:
            raise KeyError(f"Material card not found: {material_id!r}")
        if mat.zone != Zone.XYZ_MATERIAL:
            raise ValueError(f"Card {material_id!r} is not an attached Xyz material")

        dest_player = normalize_player(target_player) if target_player is not None else mat.owner
        return self.move_card(material_id, dest_player, target_zone)

    # ------------------------------------------------------------------
    # Tokens & Counters
    # ------------------------------------------------------------------

    def spawn_token(
        self,
        player: str,
        slot: Optional[int] = None,
        name: str = "Token",
        atk: int = 0,
        def_: int = 0,
    ) -> CardInstance:
        p = normalize_player(player)
        board = self.state.players[p]
        if slot is None:
            try:
                resolved_slot = next(i for i, c in enumerate(board.mmz) if c is None)
            except StopIteration as exc:
                raise ValueError(f"All 5 MMZ slots are occupied for {p.upper()}") from exc
        else:
            if not (0 <= slot < 5):
                raise ValueError(f"MMZ slot must be 0..4, got {slot}")
            if board.mmz[slot] is not None:
                raise ValueError(f"{p.upper()} MMZ slot {slot} is already occupied")
            resolved_slot = slot

        self._push_undo()
        tok = CardInstance(
            instance_id=self._next_instance_id(),
            card_id=0,
            name=name.strip() or "Token",
            owner=p,
            controller=p,
            zone=Zone.MMZ,
            slot_index=resolved_slot,
            position=Position.ATK,
            face_down=False,
            counters={},
            is_token=True,
            attached_xyz=[],
            card_type="token",
            atk=int(atk),
            def_=int(def_),
            image_id=None,
        )
        board.mmz[resolved_slot] = tok
        self._log(
            f"{p.upper()} spawned {tok.name} ({tok.atk}/{tok.def_}) in MMZ {resolved_slot + 1}.",
            actor=p,
        )
        return tok

    def remove_token(self, instance_id: str) -> CardInstance:
        card = self.find_card(instance_id)
        if card is None:
            raise KeyError(f"Token not found: {instance_id!r}")
        if not card.is_token:
            raise ValueError(f"Card {card.name!r} is not a token")

        self._push_undo()
        removed, _ = self._find_and_remove_card(instance_id)
        self._detach_overlays_to_gy(removed)
        removed.counters.clear()
        removed.slot_index = None
        self._log(
            f"{removed.controller.upper()} removed token '{removed.name}'.",
            actor=removed.controller,
        )
        return removed

    def adjust_counters(
        self,
        instance_id: str,
        counter_type: str = "generic",
        delta: int = 1,
    ) -> int:
        card = self.find_card(instance_id)
        if card is None:
            raise KeyError(f"Card instance not found: {instance_id!r}")
        ctype = (counter_type or "generic").strip() or "generic"

        self._push_undo()
        new_val = max(0, card.counters.get(ctype, 0) + int(delta))
        if new_val == 0:
            card.counters.pop(ctype, None)
        else:
            card.counters[ctype] = new_val

        sign = "+" if delta >= 0 else ""
        self._log(
            f"{card.controller.upper()} adjusted '{ctype}' counters on {card.name} ({sign}{delta} → {new_val}).",
            actor=card.controller,
        )
        return new_val

    # ------------------------------------------------------------------
    # Life Points, Phases, Turns, Coin, Die
    # ------------------------------------------------------------------

    def adjust_lp(
        self,
        player: str,
        delta_or_set: int = 0,
        mode: Literal["delta", "set", "halve"] = "delta",
    ) -> int:
        p = normalize_player(player)
        board = self.state.players[p]
        if mode not in ("delta", "set", "halve"):
            raise ValueError(f"Invalid LP mode: {mode!r}")

        self._push_undo()
        old_lp = board.lp
        if mode == "delta":
            board.lp = max(0, old_lp + int(delta_or_set))
            sign = "+" if delta_or_set >= 0 else ""
            self._log(f"{p.upper()} LP {sign}{delta_or_set} → {board.lp}.", actor=p)
        elif mode == "set":
            board.lp = max(0, int(delta_or_set))
            self._log(f"{p.upper()} LP set to {board.lp}.", actor=p)
        elif mode == "halve":
            board.lp = (old_lp + 1) // 2 if old_lp > 0 else 0
            self._log(f"{p.upper()} LP halved ({old_lp} → {board.lp}).", actor=p)
        return board.lp

    def set_phase(self, phase: Union[Phase, str]) -> Phase:
        ph = normalize_phase(phase)
        self._push_undo()
        self.state.phase = ph
        self._log(
            f"{self.state.active_player.upper()} entered {ph.value}.",
            actor=self.state.active_player,
        )
        return ph

    def next_phase(self) -> Phase:
        idx = PHASE_ORDER.index(self.state.phase)
        if idx + 1 < len(PHASE_ORDER):
            return self.set_phase(PHASE_ORDER[idx + 1])
        self.next_turn()
        return self.state.phase

    def next_turn(self) -> int:
        self._push_undo()
        self.state.turn += 1
        self.state.active_player = "p2" if self.state.active_player == "p1" else "p1"
        self.state.phase = Phase.DP
        self._log(
            f"Turn {self.state.turn} started ({self.state.active_player.upper()}).",
            actor=self.state.active_player,
        )
        return self.state.turn

    def flip_coin(self) -> Literal["HEADS", "TAILS"]:
        self._push_undo()
        res: Literal["HEADS", "TAILS"] = "HEADS" if self._rng.random() < 0.5 else "TAILS"
        self.state.last_coin = res
        self._log(f"Coin flip: {res}.")
        return res

    def roll_die(self) -> int:
        self._push_undo()
        res = self._rng.randint(1, 6)
        self.state.last_die = res
        self._log(f"Die roll (d6): {res}.")
        return res

    # ------------------------------------------------------------------
    # Undo / Redo
    # ------------------------------------------------------------------

    def undo(self) -> bool:
        if not self._undo_stack:
            return False
        self._redo_stack.append((copy.deepcopy(self.state), self._rng.getstate()))
        prev_state, prev_rng = self._undo_stack.pop()
        self.state = prev_state
        self._rng.setstate(prev_rng)
        return True

    def redo(self) -> bool:
        if not self._redo_stack:
            return False
        self._undo_stack.append((copy.deepcopy(self.state), self._rng.getstate()))
        next_state, next_rng = self._redo_stack.pop()
        self.state = next_state
        self._rng.setstate(next_rng)
        return True
