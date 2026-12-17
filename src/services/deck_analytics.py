"""Pure-Python deck analytics, opening test-hand simulator, and quick-add zone router.

Zero NiceGUI imports so every function is fast, deterministic, and directly testable.
"""

from __future__ import annotations

from dataclasses import dataclass, field
import math
import random
from typing import Dict, List, Optional, Sequence, Tuple

from src.core.models import ApiCard, Collection, Deck

UNASSIGNED_STORAGE_SENTINEL = "__UNASSIGNED__"

# Common hand-trap card names (lowercased substrings) used for quick deck heuristics.
_KNOWN_HAND_TRAP_NAMES = (
    "ash blossom",
    "maxx \"c\"",
    "effect veiler",
    "infinite impermanence",
    "nibiru, the primal being",
    "droll & lock bird",
    "ghost ogre",
    "ghost belle",
    "ghost mourner",
    "ghost reaper",
    "dimension shifter",
    "d.d. crow",
    "skull meister",
    "artifact lancea",
    "psy-framegear gamma",
    "fantastical dragon phantazmay",
    "mulcharmy",
    "bystial",
    "dominus impulse",
    "dominus purge",
    "retaliating \"c\"",
)


@dataclass
class DeckBreakdown:
    """Aggregated composition, curve, archetype, hand-trap, and ownership stats for a deck."""

    main_count: int = 0
    extra_count: int = 0
    side_count: int = 0
    total_count: int = 0

    main_monster_count: int = 0
    main_spell_count: int = 0
    main_trap_count: int = 0
    main_unknown_count: int = 0

    level_distribution: Dict[int, int] = field(default_factory=dict)
    rank_distribution: Dict[int, int] = field(default_factory=dict)
    link_distribution: Dict[int, int] = field(default_factory=dict)
    curve_summary: Dict[str, int] = field(default_factory=dict)

    archetype_counts: Dict[str, int] = field(default_factory=dict)
    hand_trap_count: int = 0
    hand_trap_cards: List[Tuple[int, str, int]] = field(default_factory=list)

    has_reference_collection: bool = False
    total_needed: int = 0
    total_owned: int = 0
    total_missing: int = 0
    owned_by_card: Dict[int, int] = field(default_factory=dict)
    missing_by_card: Dict[int, int] = field(default_factory=dict)


@dataclass
class TestHandState:
    """Immutable snapshot of an opening test-hand simulation."""

    hand: List[int] = field(default_factory=list)
    remaining_deck: List[int] = field(default_factory=list)
    seed: int = 0
    draws_taken: int = 0
    mulligan_count: int = 0


@dataclass
class ZoneRouteResult:
    """Result of routing a quick-add request to Main, Extra, or Side Deck."""

    target_zone: str
    rerouted: bool = False
    current_copies: int = 0
    max_copies: int = 3
    exceeds_limit: bool = False
    zone_count: int = 0
    zone_limit: int = 60
    exceeds_zone_limit: bool = False
    feedback: Optional[str] = None


def _build_alt_art_lookup(
    api_card_map: Optional[Dict[int, ApiCard]] = None,
    alt_art_map: Optional[Dict[int, int]] = None,
) -> Dict[int, int]:
    lookup: Dict[int, int] = dict(alt_art_map or {})
    if api_card_map:
        for cid, card in api_card_map.items():
            if card.id != cid:
                lookup.setdefault(cid, card.id)
            for img in card.card_images or []:
                if img.id is not None and img.id != card.id:
                    lookup.setdefault(img.id, card.id)
    return lookup


def _resolve_base_id(card_id: int, alt_lookup: Dict[int, int]) -> int:
    return alt_lookup.get(card_id, card_id)


def is_hand_trap_card(card: Optional[ApiCard]) -> bool:
    """Heuristic check for common Yu-Gi-Oh hand traps."""
    if not card:
        return False
    name_l = (card.name or "").lower()
    if any(token in name_l for token in _KNOWN_HAND_TRAP_NAMES):
        return True
    desc_l = (card.desc or "").lower()
    if "monster" in (card.type or "").lower():
        if "(quick effect)" in desc_l and (
            "discard this card" in desc_l or "send this card from your hand" in desc_l
        ):
            return True
    if "trap" in (card.type or "").lower() and "activate this card from your hand" in desc_l:
        return True
    return False


def compute_filtered_owned_map(
    collection: Optional[Collection],
    reference_storage: Optional[str] = None,
    alt_art_map: Optional[Dict[int, int]] = None,
) -> Dict[int, int]:
    """Computes {base_card_id: owned_quantity} respecting optional reference_storage."""
    if not collection:
        return {}

    alt_lookup = alt_art_map or {}
    owned_map: Dict[int, int] = {}

    for col_card in collection.cards:
        base_id = alt_lookup.get(col_card.card_id, col_card.card_id)
        if reference_storage is None:
            qty = col_card.total_quantity
        else:
            qty = 0
            for variant in col_card.variants:
                for entry in variant.entries:
                    if entry.quantity <= 0:
                        continue
                    if reference_storage == UNASSIGNED_STORAGE_SENTINEL:
                        if entry.storage_location is None:
                            qty += entry.quantity
                    elif entry.storage_location == reference_storage:
                        qty += entry.quantity

        if qty > 0:
            owned_map[base_id] = owned_map.get(base_id, 0) + qty

    return owned_map


def analyze_deck(
    deck: Optional[Deck],
    api_card_map: Optional[Dict[int, ApiCard]] = None,
    collection: Optional[Collection] = None,
    reference_storage: Optional[str] = None,
    alt_art_map: Optional[Dict[int, int]] = None,
) -> DeckBreakdown:
    """Computes deck composition, Level/Rank/Link curve, archetypes, hand traps, and ownership."""
    if not deck:
        return DeckBreakdown(has_reference_collection=collection is not None)

    card_map = api_card_map or {}
    alt_lookup = _build_alt_art_lookup(card_map, alt_art_map)

    main_ids = list(deck.main or [])
    extra_ids = list(deck.extra or [])
    side_ids = list(deck.side or [])

    main_monster = 0
    main_spell = 0
    main_trap = 0
    main_unknown = 0

    level_dist: Dict[int, int] = {}
    rank_dist: Dict[int, int] = {}
    link_dist: Dict[int, int] = {}
    archetype_raw: Dict[str, int] = {}
    hand_trap_counts: Dict[int, Tuple[str, int]] = {}
    needed_by_base: Dict[int, int] = {}

    # Main Deck breakdown & hand-trap counts
    for raw_id in main_ids:
        base_id = _resolve_base_id(raw_id, alt_lookup)
        needed_by_base[base_id] = needed_by_base.get(base_id, 0) + 1
        card = card_map.get(base_id)
        if not card:
            main_unknown += 1
            continue

        ctype = card.type or ""
        if "Monster" in ctype:
            main_monster += 1
            if card.level is not None:
                level_dist[card.level] = level_dist.get(card.level, 0) + 1
        elif "Spell" in ctype:
            main_spell += 1
        elif "Trap" in ctype:
            main_trap += 1
        else:
            main_unknown += 1

        if card.archetype:
            archetype_raw[card.archetype] = archetype_raw.get(card.archetype, 0) + 1

        if is_hand_trap_card(card):
            prev_name, prev_qty = hand_trap_counts.get(base_id, (card.name, 0))
            hand_trap_counts[base_id] = (prev_name, prev_qty + 1)

    # Extra Deck curve (Level for Fusion/Synchro, Rank for Xyz, Link rating for Link) & archetypes
    for raw_id in extra_ids:
        base_id = _resolve_base_id(raw_id, alt_lookup)
        needed_by_base[base_id] = needed_by_base.get(base_id, 0) + 1
        card = card_map.get(base_id)
        if not card:
            continue

        ctype = card.type or ""
        if "Link" in ctype and card.linkval is not None:
            link_dist[card.linkval] = link_dist.get(card.linkval, 0) + 1
        elif "XYZ" in ctype.upper() and card.level is not None:
            rank_dist[card.level] = rank_dist.get(card.level, 0) + 1
        elif card.level is not None:
            level_dist[card.level] = level_dist.get(card.level, 0) + 1

        if card.archetype:
            archetype_raw[card.archetype] = archetype_raw.get(card.archetype, 0) + 1

    # Side Deck ownership & archetypes
    for raw_id in side_ids:
        base_id = _resolve_base_id(raw_id, alt_lookup)
        needed_by_base[base_id] = needed_by_base.get(base_id, 0) + 1
        card = card_map.get(base_id)
        if card and card.archetype:
            archetype_raw[card.archetype] = archetype_raw.get(card.archetype, 0) + 1

    # Sort distributions cleanly
    level_dist = dict(sorted(level_dist.items()))
    rank_dist = dict(sorted(rank_dist.items()))
    link_dist = dict(sorted(link_dist.items()))

    curve_summary: Dict[str, int] = {}
    for lvl, cnt in level_dist.items():
        curve_summary[f"Lv {lvl}"] = cnt
    for rnk, cnt in rank_dist.items():
        curve_summary[f"Rk {rnk}"] = cnt
    for lnk, cnt in link_dist.items():
        curve_summary[f"Link-{lnk}"] = cnt

    archetype_counts = dict(
        sorted(archetype_raw.items(), key=lambda item: (-item[1], item[0].lower()))
    )
    hand_trap_cards = sorted(
        [(cid, name, qty) for cid, (name, qty) in hand_trap_counts.items()],
        key=lambda item: (-item[2], item[1].lower()),
    )
    hand_trap_total = sum(qty for _, _, qty in hand_trap_cards)

    total_needed = len(main_ids) + len(extra_ids) + len(side_ids)
    has_ref = collection is not None
    owned_by_card: Dict[int, int] = {}
    missing_by_card: Dict[int, int] = {}

    if has_ref:
        owned_map = compute_filtered_owned_map(
            collection,
            reference_storage=reference_storage,
            alt_art_map=alt_lookup,
        )
        total_owned = 0
        for base_id, req in needed_by_base.items():
            have = owned_map.get(base_id, 0)
            used_owned = min(req, have)
            owned_by_card[base_id] = have
            total_owned += used_owned
            if have < req:
                missing_by_card[base_id] = req - have
        total_missing = total_needed - total_owned
    else:
        total_owned = total_needed
        total_missing = 0

    return DeckBreakdown(
        main_count=len(main_ids),
        extra_count=len(extra_ids),
        side_count=len(side_ids),
        total_count=total_needed,
        main_monster_count=main_monster,
        main_spell_count=main_spell,
        main_trap_count=main_trap,
        main_unknown_count=main_unknown,
        level_distribution=level_dist,
        rank_distribution=rank_dist,
        link_distribution=link_dist,
        curve_summary=curve_summary,
        archetype_counts=archetype_counts,
        hand_trap_count=hand_trap_total,
        hand_trap_cards=hand_trap_cards,
        has_reference_collection=has_ref,
        total_needed=total_needed,
        total_owned=total_owned,
        total_missing=total_missing,
        owned_by_card=owned_by_card,
        missing_by_card=missing_by_card,
    )


def opening_hand_probability(
    deck_size: int,
    successes: int,
    hand_size: int = 5,
    min_hits: int = 1,
) -> float:
    """Hypergeometric probability of drawing at least `min_hits` successes in `hand_size` cards."""
    if deck_size <= 0 or hand_size <= 0 or min_hits <= 0:
        return 0.0
    effective_hand = min(hand_size, deck_size)
    clamped_successes = max(0, min(successes, deck_size))
    if clamped_successes < min_hits:
        return 0.0

    total_ways = math.comb(deck_size, effective_hand)
    if total_ways == 0:
        return 0.0

    failures = deck_size - clamped_successes
    favorable = 0
    max_k = min(clamped_successes, effective_hand)
    for k in range(min_hits, max_k + 1):
        rem = effective_hand - k
        if rem <= failures:
            favorable += math.comb(clamped_successes, k) * math.comb(failures, rem)

    return favorable / total_ways


def draw_test_hand(
    main_deck_ids: Sequence[int],
    count: int = 5,
    seed: Optional[int] = None,
) -> TestHandState:
    """Draws an opening test hand without mutating `main_deck_ids`.

    When `seed` is provided, the shuffle and resulting hand are 100% deterministic.
    """
    actual_seed = seed if seed is not None else random.SystemRandom().randrange(1, 2**31)
    pool = list(main_deck_ids)
    rng = random.Random(actual_seed)
    rng.shuffle(pool)

    draw_n = min(max(0, count), len(pool))
    return TestHandState(
        hand=pool[:draw_n],
        remaining_deck=pool[draw_n:],
        seed=actual_seed,
        draws_taken=draw_n,
        mulligan_count=0,
    )


def draw_next_card(state: TestHandState) -> Tuple[TestHandState, Optional[int]]:
    """Draws the next card from `state.remaining_deck` without mutating `state`."""
    if not state.remaining_deck:
        return (
            TestHandState(
                hand=list(state.hand),
                remaining_deck=[],
                seed=state.seed,
                draws_taken=state.draws_taken,
                mulligan_count=state.mulligan_count,
            ),
            None,
        )

    next_card = state.remaining_deck[0]
    new_state = TestHandState(
        hand=list(state.hand) + [next_card],
        remaining_deck=list(state.remaining_deck[1:]),
        seed=state.seed,
        draws_taken=state.draws_taken + 1,
        mulligan_count=state.mulligan_count,
    )
    return new_state, next_card


def mulligan_test_hand(
    main_deck_ids: Sequence[int],
    previous_state: Optional[TestHandState] = None,
    count: int = 5,
    seed: Optional[int] = None,
) -> TestHandState:
    """Reshuffles `main_deck_ids` into a fresh hand without mutating the deck."""
    if seed is not None:
        next_seed = seed
    elif previous_state is not None:
        candidate = random.SystemRandom().randrange(1, 2**31)
        next_seed = candidate if candidate != previous_state.seed else (previous_state.seed + 1) % (2**31)
    else:
        next_seed = random.SystemRandom().randrange(1, 2**31)

    fresh = draw_test_hand(main_deck_ids, count=count, seed=next_seed)
    fresh.mulligan_count = (previous_state.mulligan_count + 1) if previous_state is not None else 1
    return fresh


def resolve_target_zone(
    api_card: Optional[ApiCard],
    requested_zone: Optional[str] = None,
    current_deck: Optional[Deck] = None,
    banlist_map: Optional[Dict[str, str]] = None,
    banlist_type: str = "classical",
    alt_art_map: Optional[Dict[int, int]] = None,
) -> ZoneRouteResult:
    """Resolves the target deck zone and computes copy-limit feedback.

    - Fusion / Synchro / Xyz / Link monsters automatically route to `'extra'`
      unless `'side'` is explicitly requested.
    - Non-Extra Deck cards automatically route to `'main'` unless `'side'` is
      explicitly requested.
    - Copy limits (3 default, or Banlist Forbidden/Limited/Semi-Limited) and
      zone size limits (Main 60, Extra 15, Side 15) are reported as feedback.
    """
    req = (requested_zone or "auto").strip().lower()
    if req not in ("auto", "main", "extra", "side"):
        req = "auto"

    rerouted = False
    if req == "side":
        target_zone = "side"
    elif api_card is not None:
        if api_card.is_extra_deck:
            target_zone = "extra"
            rerouted = req == "main"
        else:
            target_zone = "main"
            rerouted = req == "extra"
    else:
        target_zone = req if req in ("main", "extra", "side") else "main"

    zone_limit = 60 if target_zone == "main" else 15
    zone_count = len(getattr(current_deck, target_zone, []) or []) if current_deck else 0
    exceeds_zone_limit = (zone_count + 1) > zone_limit

    max_copies = 3
    current_copies = 0
    if api_card is not None:
        alt_lookup = alt_art_map or {}
        base_id = alt_lookup.get(api_card.id, api_card.id)
        if current_deck is not None:
            for z in ("main", "extra", "side"):
                for cid in getattr(current_deck, z, []) or []:
                    if alt_lookup.get(cid, cid) == base_id:
                        current_copies += 1

        if banlist_type != "genesys" and banlist_map:
            status = banlist_map.get(str(base_id))
            if status in ("Forbidden", "Banned"):
                max_copies = 0
            elif status == "Limited":
                max_copies = 1
            elif status == "Semi-Limited":
                max_copies = 2

    exceeds_limit = (current_copies + 1) > max_copies

    notes: List[str] = []
    if rerouted:
        zone_label = "Extra Deck" if target_zone == "extra" else "Main Deck"
        notes.append(f"Auto-routed to {zone_label}")
    if exceeds_limit:
        if max_copies == 0:
            notes.append("Forbidden on active banlist (0 allowed)")
        else:
            notes.append(f"Copy limit exceeded ({current_copies + 1}/{max_copies})")
    if exceeds_zone_limit:
        zone_label = target_zone.capitalize()
        notes.append(f"{zone_label} Deck exceeds {zone_limit} cards ({zone_count + 1}/{zone_limit})")

    return ZoneRouteResult(
        target_zone=target_zone,
        rerouted=rerouted,
        current_copies=current_copies,
        max_copies=max_copies,
        exceeds_limit=exceeds_limit,
        zone_count=zone_count,
        zone_limit=zone_limit,
        exceeds_zone_limit=exceeds_zone_limit,
        feedback=" · ".join(notes) if notes else None,
    )
