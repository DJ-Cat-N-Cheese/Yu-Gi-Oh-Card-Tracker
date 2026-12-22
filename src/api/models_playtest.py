"""Request and response models of the playtest board."""

from typing import Annotated, Dict, List, Literal, Optional, Union

from pydantic import BaseModel, ConfigDict, Field

Side = Literal["p1", "p2"]
View = Literal["both", "p1", "p2"]
Phase = Literal["DP", "SP", "MP1", "BP", "MP2", "EP"]
ZoneName = Literal["MAIN_DECK", "EXTRA_DECK", "HAND", "MMZ", "STZ", "FIELD_ZONE", "GY", "BANISHED", "EMZ", "XYZ_MATERIAL"]
TargetZone = Literal["MAIN_DECK", "EXTRA_DECK", "HAND", "MMZ", "STZ", "FIELD_ZONE", "GY", "BANISHED", "EMZ"]
Kind = Literal["monster", "extra_monster", "spell", "field_spell", "trap", "token", "hidden"]
Verb = Literal[
    "normal_summon", "set_monster", "special_summon_atk", "special_summon_def", "activate", "set_st", "flip_summon", "flip_face_up",
    "flip_face_down", "change_position", "move_zone", "to_gy", "banish", "banish_fd", "to_hand", "deck_top", "deck_bottom", "to_extra",
]
CardRef = Annotated[str, Field(min_length=1, max_length=20, description="`id` of a card on the board")]


class _Input(BaseModel):
    model_config = ConfigDict(extra="forbid")


class DeckRef(_Input):
    filename: str = Field(min_length=1, max_length=300)
    folder: str = Field("main", max_length=1000, description="`main` is the root")


class DuelSetup(_Input):
    you: DeckRef
    other: Optional[DeckRef] = Field(None, description="Without it the other side is empty")
    first: Side = "p1"
    view: View = Field("both", description="`p1`, `p2`: the hand, Deck and face-down cards of the other side are not sent")
    seed: Optional[str] = Field(None, max_length=100, description="The same text gives the same order again")


class Play(_Input):
    """What the menu of a card does. Without a place the first free one is taken."""

    action: Literal["play"]
    card: CardRef
    verb: Verb
    zone: Optional[TargetZone] = None
    slot: Optional[int] = Field(None, ge=0, le=4)
    player: Optional[Side] = None


class Move(_Input):
    """A card to any place, whatever the rules say: what dragging does."""

    action: Literal["move"]
    card: CardRef
    zone: TargetZone
    slot: Optional[int] = Field(None, ge=0, le=4)
    player: Optional[Side] = Field(None, description="Without it the owner of the card")
    position: Optional[Literal["ATK", "DEF", "FACE_DOWN_DEF"]] = None
    face_down: Optional[bool] = None
    bottom: bool = Field(False, description="Under the Deck instead of on it")


class Attack(_Input):
    action: Literal["attack"]
    card: CardRef
    target: Optional[CardRef] = Field(None, description="Without it: directly")


class OfDeck(_Input):
    action: Literal["draw", "mill", "excavate"]
    player: Side
    count: int = Field(1, ge=1, le=60)


class NewHand(_Input):
    action: Literal["new_hand"]
    player: Side
    size: int = Field(5, ge=0, le=60)


class OfSide(_Input):
    action: Literal["shuffle", "mark_searched"]
    player: Side


class SetPhase(_Input):
    action: Literal["set_phase"]
    phase: Phase


class AdjustLp(_Input):
    action: Literal["adjust_lp"]
    player: Side
    mode: Literal["delta", "set", "halve"] = "delta"
    amount: int = Field(0, ge=-1_000_000, le=1_000_000)


class OfCard(_Input):
    action: Literal["toggle_face_down", "toggle_battle_position", "remove_token"]
    card: CardRef


class SetPosition(_Input):
    action: Literal["set_position"]
    card: CardRef
    position: Literal["ATK", "DEF", "FACE_DOWN_DEF"]


class AttachMaterial(_Input):
    action: Literal["attach_material"]
    card: CardRef
    to: CardRef


class DetachMaterial(_Input):
    action: Literal["detach_material"]
    card: CardRef = Field(description="The material")
    zone: TargetZone = "GY"


class AdjustCounters(_Input):
    action: Literal["adjust_counters"]
    card: CardRef
    by: int = Field(1, ge=-99, le=99)
    kind: str = Field("generic", min_length=1, max_length=24)


class SpawnToken(_Input):
    action: Literal["spawn_token"]
    player: Side
    name: str = Field("Token", min_length=1, max_length=60)
    atk: int = Field(0, ge=0, le=99_999)
    defense: int = Field(0, ge=0, le=99_999)
    slot: Optional[int] = Field(None, ge=0, le=4)


class SetView(_Input):
    action: Literal["set_view"]
    view: View


class Simple(_Input):
    action: Literal["next_phase", "next_turn", "flip_coin", "roll_die", "undo", "redo", "reset_duel", "clear_log"]


DuelAction = Annotated[
    Union[Play, Move, Attack, OfDeck, NewHand, OfSide, SetPhase, AdjustLp, OfCard, SetPosition, AttachMaterial, DetachMaterial,
          AdjustCounters, SpawnToken, SetView, Simple],
    Field(discriminator="action"),
]


class DuelActionRequest(_Input):
    key: Optional[str] = Field(None, max_length=100, description="Send the same key again to repeat a request safely")
    page: Optional[str] = Field(None, max_length=100, description="Which page asks. Undo and Redo then only take a step that it made; "
                                "409 `not_your_step` with the board as `current` if the last one came from elsewhere")
    seen: Optional[int] = Field(None, description="For Undo and Redo of a step from elsewhere: the `version` in which it was seen")
    do: DuelAction


class BoardCard(BaseModel):
    id: str
    card_id: Optional[int] = Field(description="Passcode; null for a token and for a card that is hidden from this view")
    name: Optional[str] = Field(description="Null if it is hidden from this view")
    kind: Kind
    zone: ZoneName
    slot: Optional[int]
    owner: Side
    controller: Side
    face_down: bool
    defense_position: bool
    pendulum: bool
    atk: Optional[int]
    defense: Optional[int]
    counters: Dict[str, int]
    materials: List["BoardCard"]


class BoardSide(BaseModel):
    deck_name: Optional[str] = Field(description="Null: this side is empty")
    lp: int
    searched: bool = Field(description="Somebody looked through the Deck and has not shuffled it since")
    hand: List[BoardCard]
    monsters: List[Optional[BoardCard]] = Field(description="Five places")
    spells: List[Optional[BoardCard]] = Field(description="Five places")
    field: Optional[BoardCard]
    deck: List[BoardCard] = Field(description="Top card first")
    extra: List[BoardCard]
    grave: List[BoardCard] = Field(description="Newest first")
    banished: List[BoardCard] = Field(description="Newest first")


class Revealed(BaseModel):
    player: Side
    cards: List[str] = Field(description="Cards on top of the Deck that were turned up; they still lie there")


class DuelLogEntry(BaseModel):
    turn: int
    phase: Phase
    text: str
    player: Optional[Side]


class Duel(BaseModel):
    id: str
    version: int = Field(description="Higher after every action; an answer with a lower one is older")
    setup: DuelSetup
    seed: str = Field(description="As `seed` of a new duel it gives the same order again")
    view: View
    turn: int
    active: Side
    phase: Phase
    can_undo: bool
    can_redo: bool
    coin: Optional[Literal["HEADS", "TAILS"]]
    die: Optional[int]
    extra_zones: List[Optional[BoardCard]] = Field(description="Two places, for both sides")
    p1: BoardSide
    p2: BoardSide
    revealed: Optional[Revealed]
    log: List[DuelLogEntry] = Field(description="Newest first")


class DuelInfo(BaseModel):
    id: str
    at: str = Field(description="Last action")
    turn: int
    setup: DuelSetup
