"""Pure-Python Manual 2-Deck YGOPro-Style Tabletop Playtest Engine.

Zero UI (NiceGUI) or CV/ML dependencies so it runs cleanly in lightweight CI
and unit tests. Performs explicit manual tabletop actions with no automated
rules enforcement and never mutates source Deck models.
"""

from __future__ import annotations

import pickle
import random
import re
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

# Short phase labels used on the board and in log turn labels (DP/SP/M1/BP/M2/EP).
PHASE_SHORT: Dict[Phase, str] = {
    Phase.DP: "DP",
    Phase.SP: "SP",
    Phase.MP1: "M1",
    Phase.BP: "BP",
    Phase.MP2: "M2",
    Phase.EP: "EP",
}
PHASE_NAMES: Dict[Phase, str] = {
    Phase.DP: "Draw Phase",
    Phase.SP: "Standby Phase",
    Phase.MP1: "Main Phase 1",
    Phase.BP: "Battle Phase",
    Phase.MP2: "Main Phase 2",
    Phase.EP: "End Phase",
}

EXTRA_DECK_CARD_TYPES = frozenset({"xyz", "fusion", "synchro", "link"})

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
    key = {"M1": "MP1", "M2": "MP2"}.get(key, key)
    try:
        return Phase(key)
    except ValueError as exc:
        raise ValueError(f"Invalid phase: {phase!r}") from exc


PRIVATE_ZONES = frozenset({Zone.HAND, Zone.MAIN_DECK, Zone.EXTRA_DECK})

# Card-action verbs accepted by PlaytestEngine.play() with their display names.
PLAY_VERBS: Dict[str, str] = {
    "normal_summon": "Normal Summon",
    "set_monster": "Set",
    "special_summon_atk": "Special Summon ATK",
    "special_summon_def": "Special Summon DEF",
    "activate": "Activate",
    "set_st": "Set",
    "flip_summon": "Flip Summon",
    "flip_face_up": "Flip face-up",
    "flip_face_down": "Flip face-down",
    "change_position": "Change position",
    "move_zone": "Move to zone",
    "to_gy": "Send to GY",
    "banish": "Banish",
    "banish_fd": "Banish face-down",
    "to_hand": "To hand",
    "deck_top": "To top of Deck",
    "deck_bottom": "To bottom of Deck",
    "to_extra": "To Extra Deck",
}


def zone_label(zone: Union[Zone, str], slot: Optional[int] = None) -> str:
    """Human-readable zone name in dueling-simulator style (M1..M5, S1..S5, EMZ 1/2)."""
    z = normalize_zone(zone)
    if z == Zone.MMZ:
        return f"M{slot + 1}" if slot is not None else "Main Monster Zone"
    if z == Zone.STZ:
        return f"S{slot + 1}" if slot is not None else "Spell & Trap Zone"
    if z == Zone.EMZ:
        return f"EMZ {slot + 1}" if slot is not None else "Extra Monster Zone"
    return {
        Zone.FIELD_ZONE: "Field Zone",
        Zone.HAND: "hand",
        Zone.GY: "GY",
        Zone.BANISHED: "banishment",
        Zone.MAIN_DECK: "Deck",
        Zone.EXTRA_DECK: "Extra Deck",
        Zone.XYZ_MATERIAL: "Xyz material",
    }[z]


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
    # Spell/Trap property or monster race from card metadata (e.g. "Field", "Continuous").
    subtype: Optional[str] = None
    is_pendulum: bool = False

    @property
    def is_extra_deck_monster(self) -> bool:
        return self.card_type in EXTRA_DECK_CARD_TYPES

    @property
    def is_field_spell(self) -> bool:
        return self.card_type == "spell" and (self.subtype or "").lower() == "field"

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
    # Redacted text shown to the *other* player when the message names a hidden card.
    public_message: Optional[str] = None

    @property
    def turn_label(self) -> str:
        return f"T{self.turn} {PHASE_SHORT.get(self.phase, self.phase.value)}"

    def message_for(self, viewer: Optional[PlayerId]) -> str:
        """Return the message as seen by ``viewer`` (None = sandbox view of both sides)."""
        if viewer is None or self.public_message is None or viewer == self.actor:
            return self.message
        return self.public_message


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
    # The number the Decks were shuffled with; part of the state, so Undo brings it back too.
    seed: Optional[int] = None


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
            "subtype": None,
            "is_pendulum": False,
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
            "subtype": meta.get("race"),
            "is_pendulum": "pendulum" in str(meta.get("type") or "").lower(),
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
    # Alternate-artwork passcodes resolve to their base card: keep the deck's artwork.
    if any(getattr(img, "id", None) == card_id for img in (getattr(meta, "card_images", None) or [])):
        image_id = card_id
    return {
        "name": name,
        "card_type": card_type,
        "atk": atk,
        "def_": def_,
        "image_id": image_id,
        "subtype": getattr(meta, "race", None),
        "is_pendulum": "pendulum" in str(api_type or "").lower(),
    }


def _carry_field_position(card: "CardInstance", target_zone: Zone) -> Tuple[Position, bool]:
    """Position/face-down state a card keeps when it moves between field zones."""
    if target_zone in (Zone.STZ, Zone.FIELD_ZONE):
        return (Position.FACE_DOWN_ST if card.face_down else Position.ATK), card.face_down
    # Monster zones (MMZ/EMZ)
    if card.position == Position.FACE_DOWN_ST:
        return Position.FACE_DOWN_DEF, True
    return card.position, card.face_down


COUNTER_TYPE_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9 _\-]{0,23}")


class PlaytestEngine:
    """Deterministic, pure-Python manual tabletop sandbox engine."""

    def __init__(self, max_history: int = 200) -> None:
        self.max_history = max(1, int(max_history))
        self.state: PlaytestState = PlaytestState()
        self._rng: random.Random = random.Random()
        self._undo_stack: List[bytes] = []
        self._redo_stack: List[bytes] = []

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

    def _snapshot(self) -> bytes:
        """The board and the random numbers. Pickled: a tenth of the memory of a copy, and faster."""
        return pickle.dumps((self.state, self._rng.getstate()), pickle.HIGHEST_PROTOCOL)

    def _restore(self, snapshot: bytes) -> None:
        self.state, rng_state = pickle.loads(snapshot)  # only ever our own bytes, from memory
        self._rng.setstate(rng_state)

    def _push_undo(self) -> None:
        self._undo_stack.append(self._snapshot())
        if len(self._undo_stack) > self.max_history:
            self._undo_stack.pop(0)
        self._redo_stack.clear()

    def _log(
        self,
        message: str,
        actor: Optional[PlayerId] = None,
        public: Optional[str] = None,
    ) -> None:
        """Append a log line; ``public`` is the redacted text for the opponent's view."""
        self.state.log.insert(
            0,
            ActionLogEntry(
                turn=self.state.turn,
                phase=self.state.phase,
                message=message,
                actor=actor,
                public_message=public if public != message else None,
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
            subtype=meta.get("subtype"),
            is_pendulum=bool(meta.get("is_pendulum")),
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
            seed=seed,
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
            seed=effective_seed,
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
            f"Detached {count} Xyz material(s) from {card.name} to the GY.",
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
            self._log("Tried to draw with an empty Deck — Deck Out (0 cards remaining).", actor=p)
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
            self._log(f"Drew {drawn[0].name}.", actor=p, public="Drew a card.")
        else:
            names = ", ".join(c.name for c in drawn)
            self._log(f"Drew {len(drawn)} cards: {names}.", actor=p, public=f"Drew {len(drawn)} cards.")
        return drawn

    def mill(self, player: str, count: int = 1) -> List[CardInstance]:
        p = normalize_player(player)
        n = max(1, int(count))
        board = self.state.players[p]
        if not board.main_deck:
            self._log("Tried to send the top card of the Deck to the GY — Deck is empty.", actor=p)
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
        self._log(f"Sent the top {len(milled)} card(s) of the Deck to the GY: {names}.", actor=p)
        return milled

    def shuffle_deck(self, player: str) -> None:
        p = normalize_player(player)
        board = self.state.players[p]
        self._push_undo()
        self._rng.shuffle(board.main_deck)
        board.deck_searched = False
        self._log(f"Shuffled the Deck ({len(board.main_deck)} cards).", actor=p)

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
            self._log(f"Excavated the top {len(peeked)} card(s): {names}.", actor=p)
        else:
            self._log("Excavated 0 cards (Deck is empty).", actor=p)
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
        """Move any card to any zone with slot occupancy validation and token/Xyz cleanup.

        A field-to-field move with no explicit ``position``/``face_down`` (e.g. a drag that
        rearranges zones) keeps the card's face-down state and battle position, so moving
        a Set card never flips it face-up or reveals it in the log.
        """
        existing = self.find_card(instance_id)
        if existing is not None and position is None and face_down is None and existing.zone in FIELD_ZONES:
            tz_peek = normalize_zone(target_zone)
            if tz_peek in FIELD_ZONES:
                position, face_down = _carry_field_position(existing, tz_peek)
        card, info = self._relocate(
            instance_id,
            target_player,
            target_zone,
            target_slot=target_slot,
            position=position,
            face_down=face_down,
            deck_position=deck_position,
        )
        if info.get("vanished"):
            return card
        verb = "Moved"
        private = f"{verb} {card.name} from {info['src_label']} to {info['dest_label']}."
        public = private if info["public_name"] else f"{verb} a card from {info['src_label']} to {info['dest_label']}."
        self._log(private, actor=info["actor"], public=public)
        return card

    def _resolve_target_slot(
        self,
        tp: PlayerId,
        tz: Zone,
        instance_id: str,
        target_slot: Optional[int],
    ) -> Optional[int]:
        """Validate/auto-pick a slot index for slot-based zones (MMZ/STZ/EMZ)."""
        if tz in (Zone.MMZ, Zone.STZ):
            target_slots = self.state.players[tp].mmz if tz == Zone.MMZ else self.state.players[tp].stz
            if target_slot is None:
                try:
                    return next(i for i, c in enumerate(target_slots) if c is None)
                except StopIteration as exc:
                    raise ValueError(f"No empty {zone_label(tz)} zone for {tp.upper()}") from exc
            if not (0 <= target_slot < 5):
                raise ValueError(f"{tz.value} slot must be 0..4, got {target_slot}")
            occupant = target_slots[target_slot]
            if occupant is not None and occupant.instance_id != instance_id:
                raise ValueError(f"{tp.upper()} {zone_label(tz, target_slot)} is already occupied")
            return target_slot
        if tz == Zone.EMZ:
            if target_slot is None:
                try:
                    return next(i for i, c in enumerate(self.state.emz) if c is None)
                except StopIteration as exc:
                    raise ValueError("Both Extra Monster Zones are occupied") from exc
            if target_slot not in (0, 1):
                raise ValueError(f"EMZ slot must be 0 or 1, got {target_slot}")
            occupant = self.state.emz[target_slot]
            if occupant is not None and occupant.instance_id != instance_id:
                raise ValueError(f"{zone_label(tz, target_slot)} is already occupied")
            return target_slot
        return None

    def _relocate(
        self,
        instance_id: str,
        target_player: str,
        target_zone: Union[Zone, str],
        target_slot: Optional[int] = None,
        position: Optional[Union[Position, str]] = None,
        face_down: Optional[bool] = None,
        deck_position: Literal["top", "bottom"] = "top",
    ) -> Tuple[CardInstance, Dict[str, Any]]:
        """Core card move (undoable, validated) without the human-readable log line.

        Returns ``(card, info)`` where ``info`` carries ``src_zone``, ``src_label``,
        ``dest_label``, ``actor``, ``public_name`` (whether the name may be shown to the
        opponent) and ``vanished`` (token left the field).
        """
        tp = normalize_player(target_player)
        tz = normalize_zone(target_zone)
        if tz == Zone.XYZ_MATERIAL:
            raise ValueError("Use attach_material() to attach a card as Xyz material")

        existing = self.find_card(instance_id)
        if existing is None:
            raise KeyError(f"Card instance not found: {instance_id!r}")

        # Validate slot BEFORE mutating state
        resolved_slot = self._resolve_target_slot(tp, tz, instance_id, target_slot)
        resolved_pos: Optional[Position] = normalize_position(position) if position is not None else None

        src_slot = existing.slot_index
        was_hidden = bool(existing.face_down)
        actor: PlayerId = existing.controller

        self._push_undo()
        card, old_zone = self._find_and_remove_card(instance_id)
        src_label = zone_label(old_zone, src_slot)
        origin_private = was_hidden or old_zone in PRIVATE_ZONES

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
            self._log(f"Token '{card.name}' left the field and vanished.", actor=actor)
            return card, {
                "vanished": True,
                "src_zone": old_zone,
                "src_label": src_label,
                "dest_label": zone_label(tz),
                "actor": actor,
                "public_name": True,
            }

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
        elif tz == Zone.STZ:
            assert resolved_slot is not None
            target_board.stz[resolved_slot] = card
        elif tz == Zone.EMZ:
            assert resolved_slot is not None
            self.state.emz[resolved_slot] = card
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
                    self._log(f"{old_field.name} was replaced and sent to the GY.", actor=tp)
            target_board.field_zone = card
        elif tz == Zone.HAND:
            target_board.hand.append(card)
        elif tz == Zone.GY:
            target_board.gy.insert(0, card)
        elif tz == Zone.BANISHED:
            target_board.banished.insert(0, card)
        elif tz == Zone.MAIN_DECK:
            if deck_position == "bottom":
                target_board.main_deck.append(card)
            else:
                target_board.main_deck.insert(0, card)
        elif tz == Zone.EXTRA_DECK:
            target_board.extra_deck.insert(0, card)
        else:  # pragma: no cover
            raise ValueError(f"Unsupported target zone: {tz}")

        if tz == Zone.MAIN_DECK:
            dest_label = "bottom of Deck" if deck_position == "bottom" else "top of Deck"
        elif tz == Zone.BANISHED and card.face_down:
            dest_label = "Banished (face-down)"
        else:
            dest_label = zone_label(tz, resolved_slot)

        dest_private = card.face_down or tz in PRIVATE_ZONES
        return card, {
            "vanished": False,
            "src_zone": old_zone,
            "src_label": src_label,
            "dest_label": dest_label,
            "actor": actor,
            "public_name": not (origin_private and dest_private),
        }

    # ------------------------------------------------------------------
    # Dueling-simulator style card actions (context menu verbs)
    # ------------------------------------------------------------------

    def play(
        self,
        instance_id: str,
        verb: str,
        target_slot: Optional[int] = None,
        target_zone: Optional[Union[Zone, str]] = None,
        target_player: Optional[str] = None,
    ) -> CardInstance:
        """Perform a named card action (Normal Summon, Set, Activate, Send to GY, ...).

        Placement verbs put the card on its controller's side (or ``target_player``) in
        ``target_slot`` of ``target_zone``; without a slot the first free zone is used.
        Every verb writes one readable log line, redacted for the opponent when it
        would reveal a hidden card.
        """
        v = str(verb or "").strip().lower()
        if v not in PLAY_VERBS:
            raise ValueError(f"Unknown card action: {verb!r}")
        card = self.find_card(instance_id)
        if card is None:
            raise KeyError(f"Card instance not found: {instance_id!r}")

        on_field = card.zone in FIELD_ZONES
        default_player = card.controller if (on_field or card.zone == Zone.HAND) else card.owner
        tp = normalize_player(target_player) if target_player else default_player
        tz_override = normalize_zone(target_zone) if target_zone else None
        src_suffix = "" if card.zone == Zone.HAND else f" from {zone_label(card.zone)}"
        if card.zone == Zone.XYZ_MATERIAL:
            src_suffix = " (detached material)"

        def _place(zone: Zone, position: Position, allowed: Tuple[Zone, ...]) -> Tuple[CardInstance, Dict[str, Any]]:
            z = tz_override or zone
            if z not in allowed:
                raise ValueError(f"{PLAY_VERBS[v]} cannot place a card in {zone_label(z)}")
            return self._relocate(instance_id, tp, z, target_slot=target_slot, position=position)

        # --- On-field state changes (no zone change) -------------------------
        if v in ("flip_summon", "flip_face_up", "change_position", "flip_face_down"):
            if not on_field:
                raise ValueError(f"{PLAY_VERBS[v]} needs a card on the field")
            if v == "change_position" and card.zone not in (Zone.MMZ, Zone.EMZ):
                raise ValueError("Only monsters can change battle position")
            if v == "change_position" and card.face_down:
                raise ValueError("A face-down monster cannot change position; use Flip Summon")
            self._push_undo()
            where = zone_label(card.zone, card.slot_index)
            if v == "flip_summon":
                card.face_down = False
                card.position = Position.ATK
                self._log(f"Flip Summoned {card.name} in {where}.", actor=card.controller)
            elif v == "flip_face_up":
                card.face_down = False
                card.position = Position.DEF if card.position == Position.FACE_DOWN_DEF else Position.ATK
                verb_txt = "Activated" if card.zone in (Zone.STZ, Zone.FIELD_ZONE) else "Flipped face-up"
                self._log(f"{verb_txt} {card.name} in {where}.", actor=card.controller)
            elif v == "flip_face_down":
                card.face_down = True
                card.position = (
                    Position.FACE_DOWN_ST if card.zone in (Zone.STZ, Zone.FIELD_ZONE) else Position.FACE_DOWN_DEF
                )
                self._log(
                    f"Set {card.name} face-down in {where}.",
                    actor=card.controller,
                    public=f"Set a card face-down in {where}.",
                )
            else:  # change_position (validated above)
                if card.is_defense:
                    card.position = Position.FACE_DOWN_ATK if card.face_down else Position.ATK
                    label = "ATK"
                else:
                    card.position = Position.FACE_DOWN_DEF if card.face_down else Position.DEF
                    label = "DEF"
                name = "a face-down monster" if card.face_down else card.name
                self._log(f"Changed {name} in {where} to {label} Position.", actor=card.controller)
            return card

        if v == "activate" and on_field and card.zone in (Zone.STZ, Zone.FIELD_ZONE) and tz_override is None:
            # Activate a Set Spell/Trap (or re-activate a face-up one) in place
            return self.play(instance_id, "flip_face_up")

        is_spell_trap = card.card_type in ("spell", "trap")
        if v == "activate" and card.zone == Zone.HAND and not is_spell_trap and not card.is_pendulum:
            # Hand monster effect (e.g. a hand trap): reveal it in the log, the card stays in hand.
            self._push_undo()
            self._log(f"Activated {card.name} from hand.", actor=card.controller)
            return card
        if v in ("normal_summon", "set_monster", "special_summon_atk", "special_summon_def") and is_spell_trap:
            raise ValueError(f"{card.name} is a Spell/Trap and cannot be summoned")
        if v in ("activate", "set_st") and not (is_spell_trap or card.is_pendulum):
            raise ValueError(f"{card.name} is a monster: it cannot be placed in a Spell & Trap Zone")
        if v in ("activate", "set_st") and tz_override is not None:
            if card.is_field_spell and tz_override != Zone.FIELD_ZONE:
                raise ValueError("A Field Spell can only be placed in the Field Zone")
            if not card.is_field_spell and tz_override == Zone.FIELD_ZONE:
                raise ValueError("Only Field Spells can be placed in the Field Zone")

        # --- Placement verbs -------------------------------------------------
        monster_zones = (Zone.MMZ, Zone.EMZ)
        st_zones = (Zone.STZ, Zone.FIELD_ZONE)
        if v == "normal_summon":
            c, info = _place(Zone.MMZ, Position.ATK, (Zone.MMZ,))
            self._log(f"Normal Summoned {c.name} to {info['dest_label']}.", actor=info["actor"])
            return c
        if v == "set_monster":
            c, info = _place(Zone.MMZ, Position.FACE_DOWN_DEF, (Zone.MMZ,))
            self._log(
                f"Set {c.name} to {info['dest_label']}.",
                actor=info["actor"],
                public=f"Set a monster to {info['dest_label']}.",
            )
            return c
        if v in ("special_summon_atk", "special_summon_def"):
            pos = Position.ATK if v.endswith("atk") else Position.DEF
            c, info = _place(Zone.MMZ, pos, monster_zones)
            self._log(
                f"Special Summoned {c.name}{src_suffix} to {info['dest_label']} in {pos.value}.",
                actor=info["actor"],
            )
            return c
        if v == "activate":
            default_zone = Zone.FIELD_ZONE if card.is_field_spell else Zone.STZ
            c, info = _place(default_zone, Position.ATK, st_zones)
            self._log(f"Activated {c.name}{src_suffix} in {info['dest_label']}.", actor=info["actor"])
            return c
        if v == "set_st":
            default_zone = Zone.FIELD_ZONE if card.is_field_spell else Zone.STZ
            c, info = _place(default_zone, Position.FACE_DOWN_ST, st_zones)
            self._log(
                f"Set {c.name}{src_suffix} to {info['dest_label']}.",
                actor=info["actor"],
                public=f"Set a card to {info['dest_label']}.",
            )
            return c
        if v == "move_zone":
            if not on_field:
                raise ValueError("Move to zone needs a card on the field")
            allowed = monster_zones if card.zone in monster_zones else st_zones
            dest = tz_override or card.zone
            if dest not in allowed:
                raise ValueError(f"Cannot move {zone_label(card.zone)} card to {zone_label(dest)}")
            keep_pos = card.position
            c, info = self._relocate(instance_id, tp, dest, target_slot=target_slot, position=keep_pos)
            name = "a face-down card" if c.face_down else c.name
            self._log(f"Moved {name} from {info['src_label']} to {info['dest_label']}.", actor=info["actor"])
            return c

        # --- Off-field destinations -----------------------------------------
        owner = card.owner
        if v == "to_gy":
            c, info = self._relocate(instance_id, owner, Zone.GY)
            if not info["vanished"]:
                self._log(f"Sent {c.name} from {info['src_label']} to the GY.", actor=info["actor"])
            return c
        if v == "banish":
            c, info = self._relocate(instance_id, owner, Zone.BANISHED)
            if not info["vanished"]:
                self._log(f"Banished {c.name} from {info['src_label']}.", actor=info["actor"])
            return c
        if v == "banish_fd":
            c, info = self._relocate(instance_id, owner, Zone.BANISHED, face_down=True)
            if not info["vanished"]:
                self._log(
                    f"Banished {c.name} from {info['src_label']} face-down.",
                    actor=info["actor"],
                    public=(
                        f"Banished {c.name} from {info['src_label']} face-down."
                        if info["public_name"]
                        else f"Banished a card from {info['src_label']} face-down."
                    ),
                )
            return c
        if v == "to_hand":
            c, info = self._relocate(instance_id, owner, Zone.HAND)
            if not info["vanished"]:
                verb_txt = "Added" if info["src_zone"] in (Zone.MAIN_DECK, Zone.GY, Zone.BANISHED) else "Returned"
                private = f"{verb_txt} {c.name} from {info['src_label']} to hand."
                public = private if info["public_name"] else f"{verb_txt} a card from {info['src_label']} to hand."
                self._log(private, actor=info["actor"], public=public)
            return c
        if v in ("deck_top", "deck_bottom"):
            where = "top" if v == "deck_top" else "bottom"
            c, info = self._relocate(instance_id, owner, Zone.MAIN_DECK, deck_position=where)
            if not info["vanished"]:
                private = f"Placed {c.name} from {info['src_label']} on the {where} of the Deck."
                public = private if info["public_name"] else f"Placed a card from {info['src_label']} on the {where} of the Deck."
                self._log(private, actor=info["actor"], public=public)
            return c
        if v == "to_extra":
            c, info = self._relocate(instance_id, owner, Zone.EXTRA_DECK)
            if not info["vanished"]:
                private = f"Returned {c.name} from {info['src_label']} to the Extra Deck."
                public = private if info["public_name"] else f"Returned a card from {info['src_label']} to the Extra Deck."
                self._log(private, actor=info["actor"], public=public)
            return c
        raise ValueError(f"Unhandled card action: {verb!r}")  # pragma: no cover

    def declare_attack(self, attacker_id: str, target_id: Optional[str] = None) -> CardInstance:
        """Log an attack declaration (manual sandbox: no damage is calculated)."""
        attacker = self.find_card(attacker_id)
        if attacker is None:
            raise KeyError(f"Card instance not found: {attacker_id!r}")
        if attacker.zone not in (Zone.MMZ, Zone.EMZ):
            raise ValueError("Only a monster on the field can attack")
        if attacker.face_down:
            raise ValueError("A face-down monster cannot attack; Flip Summon it first")
        target: Optional[CardInstance] = None
        if target_id:
            target = self.find_card(target_id)
            if target is None:
                raise KeyError(f"Card instance not found: {target_id!r}")
            if target.zone not in (Zone.MMZ, Zone.EMZ):
                raise ValueError("Attack target must be a monster on the field")
            if target.instance_id == attacker.instance_id:
                raise ValueError("A monster cannot attack itself")
        self._push_undo()
        a_name = "A face-down monster" if attacker.face_down else attacker.name
        if target is None:
            self._log(f"{a_name} attacks directly.", actor=attacker.controller)
        else:
            t_name = "a face-down monster" if target.face_down else target.name
            where = zone_label(target.zone, target.slot_index)
            self._log(f"{a_name} attacks {t_name} in {where}.", actor=attacker.controller)
        return attacker

    def new_hand(self, player: str, size: int = 5) -> List[CardInstance]:
        """Shuffle the hand back into the Deck and draw a fresh hand (mulligan-style)."""
        p = normalize_player(player)
        n = max(0, int(size))
        board = self.state.players[p]
        if not board.hand and not board.main_deck:
            raise ValueError(f"{p.upper()} has no cards to draw a new hand from")
        self._push_undo()
        for card in board.hand:
            card.zone = Zone.MAIN_DECK
            card.slot_index = None
            card.position = Position.ATK
            card.face_down = False
            card.controller = p
            board.main_deck.append(card)
        board.hand = []
        self._rng.shuffle(board.main_deck)
        board.deck_searched = False
        drawn: List[CardInstance] = []
        for _ in range(min(n, len(board.main_deck))):
            card = board.main_deck.pop(0)
            card.zone = Zone.HAND
            board.hand.append(card)
            drawn.append(card)
        self._log(
            f"Shuffled the hand into the Deck and drew a new hand of {len(drawn)}.",
            actor=p,
        )
        return drawn

    def set_position(self, instance_id: str, position: Union[Position, str]) -> CardInstance:
        pos = normalize_position(position)
        card = self.find_card(instance_id)
        if card is None:
            raise KeyError(f"Card instance not found: {instance_id!r}")

        self._push_undo()
        card.position = pos
        card.face_down = pos in FACE_DOWN_POSITIONS
        name = "a face-down card" if card.face_down else card.name
        self._log(f"Changed {name} to {pos.value}.", actor=card.controller)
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
        if card.face_down:
            self._log(f"Flipped {card.name} face-down.", actor=card.controller, public="Flipped a card face-down.")
        else:
            self._log(f"Flipped {card.name} face-up.", actor=card.controller)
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
        name = "a face-down monster" if card.face_down else card.name
        self._log(f"Changed {name} to {'DEF' if card.is_defense else 'ATK'} Position.", actor=card.controller)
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
            f"Attached {src_card.name} as Xyz material to {target_ref.name}.",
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
        host = next(
            (c for c in self._field_cards() if any(m.instance_id == material_id for m in c.attached_xyz)),
            None,
        )
        card, info = self._relocate(material_id, dest_player, target_zone)
        host_txt = f" from {host.name}" if host is not None else ""
        self._log(f"Detached {card.name}{host_txt} to {info['dest_label']}.", actor=info["actor"])
        return card

    def _field_cards(self) -> List[CardInstance]:
        cards: List[CardInstance] = [c for c in self.state.emz if c is not None]
        for board in self.state.players.values():
            cards.extend(c for c in board.mmz if c is not None)
            cards.extend(c for c in board.stz if c is not None)
            if board.field_zone is not None:
                cards.append(board.field_zone)
        return cards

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
            f"Special Summoned {tok.name} ({tok.atk}/{tok.def_}) to M{resolved_slot + 1}.",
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
            f"Removed {removed.name} from the field.",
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
        if not COUNTER_TYPE_RE.fullmatch(ctype):
            raise ValueError(
                "Counter type must be 1-24 letters, digits, spaces, '-' or '_' (starting with a letter or digit)"
            )

        self._push_undo()
        new_val = max(0, card.counters.get(ctype, 0) + int(delta))
        if new_val == 0:
            card.counters.pop(ctype, None)
        else:
            card.counters[ctype] = new_val

        sign = "+" if delta >= 0 else ""
        change = f"{sign}{delta} → {new_val}"
        public: Optional[str] = None
        if card.face_down or card.zone in PRIVATE_ZONES:
            where = (
                f"a face-down card in {zone_label(card.zone, card.slot_index)}"
                if card.zone in FIELD_ZONES
                else f"a card in {zone_label(card.zone)}"
            )
            public = f"Counters ({ctype}) on {where}: {change}."
        self._log(f"Counters ({ctype}) on {card.name}: {change}.", actor=card.controller, public=public)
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
            self._log(f"LP {old_lp} → {board.lp} ({sign}{delta_or_set}).", actor=p)
        elif mode == "set":
            board.lp = max(0, int(delta_or_set))
            self._log(f"LP set to {board.lp}.", actor=p)
        elif mode == "halve":
            board.lp = (old_lp + 1) // 2 if old_lp > 0 else 0
            self._log(f"LP halved ({old_lp} → {board.lp}).", actor=p)
        return board.lp

    def set_phase(self, phase: Union[Phase, str]) -> Phase:
        ph = normalize_phase(phase)
        self._push_undo()
        self.state.phase = ph
        self._log(f"Entered the {PHASE_NAMES[ph]}.", actor=self.state.active_player)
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
            f"Turn {self.state.turn} started ({self.state.active_player.upper()}'s turn).",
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
        self._redo_stack.append(self._snapshot())
        self._restore(self._undo_stack.pop())
        return True

    def redo(self) -> bool:
        if not self._redo_stack:
            return False
        self._undo_stack.append(self._snapshot())
        self._restore(self._redo_stack.pop())
        return True
