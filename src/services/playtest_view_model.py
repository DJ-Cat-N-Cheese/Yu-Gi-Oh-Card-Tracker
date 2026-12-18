"""Pure-Python view-model serializer for the visual YGOPro-style Playtest Board.

Zero NiceGUI or CV/ML dependencies so it is fast, deterministic, and unit-testable
in lightweight CI. Masks hidden opponent card metadata so face-down / hidden
opponent cards never leak name, artwork, stats, or effect text to the client.
"""

from __future__ import annotations

import os
from typing import Any, Dict, List, Optional, Tuple

from src.services.playtest_engine import (
    CardInstance,
    PHASE_NAMES,
    PHASE_ORDER,
    PHASE_SHORT,
    PlayerId,
    PlaytestEngine,
    Zone,
)

# Visual frame categories rendered by the tabletop card component.
VALID_FRAMES = frozenset({
    "normal",
    "effect",
    "ritual",
    "fusion",
    "synchro",
    "xyz",
    "link",
    "spell",
    "trap",
    "token",
    "back",
})


def classify_visual_frame(
    card_type: str,
    api_type: Optional[str] = None,
    frame_type: Optional[str] = None,
    is_token: bool = False,
) -> str:
    """Map engine card_type + optional ApiCard type/frameType to a Yu-Gi-Oh! card frame."""
    if is_token or card_type == "token":
        return "token"
    ft = (frame_type or "").lower()
    t = (api_type or "").lower()
    ct = (card_type or "").lower()

    for key in ("spell", "trap", "xyz", "fusion", "synchro", "link", "ritual"):
        if key in ft or key in t or ct == key:
            return key
    if "normal" in ft or "normal monster" in t:
        return "normal"
    if "effect" in ft or "effect" in t or ct == "monster":
        return "effect"
    return "effect"


def resolve_card_image_urls(
    image_id: Optional[int],
    card_id: int,
    images_dir: str = os.path.join("data", "images"),
    alt_img_dir: str = os.path.join("data", "img"),
) -> Tuple[Optional[str], Optional[str]]:
    """Resolve local cached card artwork URLs (/images/{id}.jpg, fallback /data/img/{id}.jpg).

    Returns ``(primary_url, fallback_url)``. Only returns URLs for files that exist on
    disk so the browser never triggers 404 console errors and falls back immediately to
    the rich Yu-Gi-Oh! card frame renderer when local artwork is absent.
    """
    candidates: List[int] = []
    if image_id and image_id > 0:
        candidates.append(int(image_id))
    if card_id and card_id > 0 and card_id not in candidates:
        candidates.append(int(card_id))

    found: List[str] = []
    for cid in candidates:
        p1 = os.path.join(images_dir, f"{cid}.jpg")
        if os.path.exists(p1):
            url = f"/images/{cid}.jpg"
            if url not in found:
                found.append(url)
        p2 = os.path.join(alt_img_dir, f"{cid}.jpg")
        if os.path.exists(p2):
            url = f"/data/img/{cid}.jpg"
            if url not in found:
                found.append(url)

    primary = found[0] if len(found) >= 1 else None
    fallback = found[1] if len(found) >= 2 else None
    return primary, fallback


def card_action_kind(card: CardInstance) -> str:
    """Classify a card for the context-sensitive action menu.

    One of ``monster``, ``extra_monster``, ``spell``, ``field_spell``, ``trap`` or ``token``.
    """
    if card.is_token or card.card_type == "token":
        return "token"
    if card.card_type == "spell":
        return "field_spell" if card.is_field_spell else "spell"
    if card.card_type == "trap":
        return "trap"
    if card.is_extra_deck_monster:
        return "extra_monster"
    return "monster"


def resolve_large_image_url(
    image_id: Optional[int],
    images_dir: str = os.path.join("data", "images"),
) -> Optional[str]:
    """Return the cached high-resolution artwork URL for the preview panel, if present."""
    if not image_id or int(image_id) <= 0:
        return None
    if os.path.exists(os.path.join(images_dir, f"{int(image_id)}_high.jpg")):
        return f"/images/{int(image_id)}_high.jpg"
    return None


def card_accessible_label(card: CardInstance, hide_face: bool = False) -> str:
    """Return a non-leaking accessible title/aria-label for a card tile."""
    if card.face_down or hide_face:
        return "Hidden card" if card.zone == Zone.HAND else "Face-down card"
    return card.name


def _extract_api_details(card: CardInstance, card_lookup: Optional[Dict[int, Any]]) -> Dict[str, Any]:
    """Extract rich inspector metadata (level, attribute, race, desc, frame) from ApiCard or dict."""
    meta = card_lookup.get(card.card_id) if (card_lookup and card.card_id) else None
    if meta is None:
        frame = classify_visual_frame(card.card_type, is_token=card.is_token)
        return {
            "frame": frame,
            "api_type": "Token" if card.is_token else card.card_type.title(),
            "attribute": None,
            "race": None,
            "level": None,
            "linkval": None,
            "scale": None,
            "typeline": None,
            "desc": "Monster Token." if card.is_token else "",
        }

    if isinstance(meta, dict):
        api_type = meta.get("type")
        frame_type = meta.get("frameType")
        return {
            "frame": classify_visual_frame(card.card_type, api_type, frame_type, is_token=card.is_token),
            "api_type": api_type or card.card_type.title(),
            "attribute": meta.get("attribute"),
            "race": meta.get("race"),
            "level": meta.get("level"),
            "linkval": meta.get("linkval"),
            "scale": meta.get("scale"),
            "typeline": meta.get("typeline"),
            "desc": str(meta.get("desc") or ""),
        }

    api_type = getattr(meta, "type", None)
    frame_type = getattr(meta, "frameType", None)
    return {
        "frame": classify_visual_frame(card.card_type, api_type, frame_type, is_token=card.is_token),
        "api_type": api_type or card.card_type.title(),
        "attribute": getattr(meta, "attribute", None),
        "race": getattr(meta, "race", None),
        "level": getattr(meta, "level", None),
        "linkval": getattr(meta, "linkval", None),
        "scale": getattr(meta, "scale", None),
        "typeline": getattr(meta, "typeline", None),
        "desc": str(getattr(meta, "desc", "") or ""),
    }


def _serialize_card(
    card: CardInstance,
    card_lookup: Optional[Dict[int, Any]],
    perspective: str,
    hide_face: bool = False,
    images_dir: str = os.path.join("data", "images"),
    alt_img_dir: str = os.path.join("data", "img"),
) -> Dict[str, Any]:
    """Serialize a single CardInstance with strict opponent face-down/hidden masking."""
    is_hidden = bool(card.face_down or hide_face)
    viewer: Optional[PlayerId] = perspective if perspective in ("p1", "p2") else None
    is_opponent_hidden = bool(is_hidden and viewer is not None and card.controller != viewer)

    label = card_accessible_label(card, hide_face=hide_face)
    is_def = bool(card.is_defense and card.zone in (Zone.MMZ, Zone.EMZ))

    # Attached Xyz materials (always public once attached in TCG/OCG)
    xyz_mats: List[Dict[str, Any]] = []
    for mat in card.attached_xyz:
        m_img, m_fb = resolve_card_image_urls(mat.image_id, mat.card_id, images_dir, alt_img_dir)
        m_det = _extract_api_details(mat, card_lookup)
        xyz_mats.append({
            "id": mat.instance_id,
            "card_id": mat.card_id,
            "name": mat.name,
            "frame": m_det["frame"],
            "img": m_img,
            "fallback_img": m_fb,
            "atk": mat.atk,
            "def_": mat.def_,
        })

    if is_opponent_hidden:
        # Strict masking: never leak hidden opponent card identity, art, stats, or effect text
        return {
            "id": card.instance_id,
            "card_id": 0,
            "name": label,
            "accessible_label": label,
            "owner": card.owner,
            "controller": card.controller,
            "zone": card.zone.value,
            "slot_index": card.slot_index,
            "position": card.position.value,
            "is_def": is_def,
            "face_down": True,
            "hidden": True,
            "is_token": False,
            "frame": "back",
            "card_type": "hidden",
            "kind": "hidden",
            "is_pendulum": False,
            "typeline": None,
            "api_type": "",
            "attribute": None,
            "race": None,
            "level": None,
            "linkval": None,
            "scale": None,
            "atk": None,
            "def_": None,
            "desc": "",
            "img": None,
            "fallback_img": None,
            "xyz_count": len(xyz_mats),
            "xyz_materials": xyz_mats,
            "counters": dict(card.counters),
            "total_counters": card.total_counters,
            "peek": None,
        }

    details = _extract_api_details(card, card_lookup)
    img, fallback_img = resolve_card_image_urls(card.image_id, card.card_id, images_dir, alt_img_dir)
    img_large = resolve_large_image_url(card.image_id or card.card_id, images_dir) if img else None

    if is_hidden:
        # Own face-down card (or sandbox 'both' perspective): board tile shows card back &
        # masked label, while `peek` allows the controller to inspect it in the zoom panel.
        peek_info = {
            "card_id": card.card_id,
            "name": card.name,
            "frame": details["frame"],
            "api_type": details["api_type"],
            "attribute": details["attribute"],
            "race": details["race"],
            "level": details["level"],
            "linkval": details["linkval"],
            "scale": details["scale"],
            "typeline": details["typeline"],
            "kind": card_action_kind(card),
            "is_pendulum": card.is_pendulum,
            "atk": card.atk,
            "def_": card.def_,
            "desc": details["desc"],
            "img": img,
            "img_large": img_large,
            "fallback_img": fallback_img,
        }
        return {
            "id": card.instance_id,
            "card_id": 0,
            "name": label,
            "accessible_label": label,
            "owner": card.owner,
            "controller": card.controller,
            "zone": card.zone.value,
            "slot_index": card.slot_index,
            "position": card.position.value,
            "is_def": is_def,
            "face_down": True,
            "hidden": True,
            "is_token": card.is_token,
            "frame": "back",
            "card_type": card.card_type,
            "kind": card_action_kind(card),
            "is_pendulum": card.is_pendulum,
            "typeline": None,
            "api_type": "",
            "attribute": None,
            "race": None,
            "level": None,
            "linkval": None,
            "scale": None,
            "atk": None,
            "def_": None,
            "desc": "",
            "img": None,
            "fallback_img": None,
            "xyz_count": len(xyz_mats),
            "xyz_materials": xyz_mats,
            "counters": dict(card.counters),
            "total_counters": card.total_counters,
            "peek": peek_info,
        }

    return {
        "id": card.instance_id,
        "card_id": card.card_id,
        "name": card.name,
        "accessible_label": label,
        "owner": card.owner,
        "controller": card.controller,
        "zone": card.zone.value,
        "slot_index": card.slot_index,
        "position": card.position.value,
        "is_def": is_def,
        "face_down": False,
        "hidden": False,
        "is_token": card.is_token,
        "frame": details["frame"],
        "card_type": card.card_type,
        "kind": card_action_kind(card),
        "is_pendulum": card.is_pendulum,
        "typeline": details["typeline"],
        "api_type": details["api_type"],
        "attribute": details["attribute"],
        "race": details["race"],
        "level": details["level"],
        "linkval": details["linkval"],
        "scale": details["scale"],
        "atk": card.atk,
        "def_": card.def_,
        "desc": details["desc"],
        "img": img,
        "img_large": img_large,
        "fallback_img": fallback_img,
        "xyz_count": len(xyz_mats),
        "xyz_materials": xyz_mats,
        "counters": dict(card.counters),
        "total_counters": card.total_counters,
        "peek": None,
    }


def serialize_playtest_state(
    engine: PlaytestEngine,
    card_lookup: Optional[Dict[int, Any]] = None,
    perspective: str = "both",
    selected_id: Optional[str] = None,
    excavated_player: Optional[PlayerId] = None,
    excavated_cards: Optional[List[CardInstance]] = None,
    images_dir: str = os.path.join("data", "images"),
    alt_img_dir: str = os.path.join("data", "img"),
) -> Dict[str, Any]:
    """Serialize the complete PlaytestEngine state into a JSON-ready tabletop payload."""
    st = engine.state
    persp = perspective if perspective in ("both", "p1", "p2") else "both"
    top_player: PlayerId = "p1" if persp == "p2" else "p2"
    bottom_player: PlayerId = "p2" if persp == "p2" else "p1"
    viewer: Optional[PlayerId] = persp if persp in ("p1", "p2") else None

    players_payload: Dict[str, Any] = {}
    for pid in ("p1", "p2"):
        board = st.players[pid]
        hide_hand = bool(persp != "both" and pid == top_player)
        hide_private_piles = bool(viewer is not None and pid != viewer)

        hand_ser = [
            _serialize_card(c, card_lookup, persp, hide_face=hide_hand, images_dir=images_dir, alt_img_dir=alt_img_dir)
            for c in board.hand
        ]
        mmz_ser = [
            _serialize_card(c, card_lookup, persp, hide_face=False, images_dir=images_dir, alt_img_dir=alt_img_dir)
            if c is not None
            else None
            for c in board.mmz
        ]
        stz_ser = [
            _serialize_card(c, card_lookup, persp, hide_face=False, images_dir=images_dir, alt_img_dir=alt_img_dir)
            if c is not None
            else None
            for c in board.stz
        ]
        field_ser = (
            _serialize_card(
                board.field_zone, card_lookup, persp, hide_face=False, images_dir=images_dir, alt_img_dir=alt_img_dir
            )
            if board.field_zone is not None
            else None
        )

        gy_ser = [
            _serialize_card(c, card_lookup, persp, hide_face=False, images_dir=images_dir, alt_img_dir=alt_img_dir)
            for c in board.gy
        ]
        banished_ser = [
            _serialize_card(c, card_lookup, persp, hide_face=False, images_dir=images_dir, alt_img_dir=alt_img_dir)
            for c in board.banished
        ]
        main_deck_ser = [
            _serialize_card(
                c, card_lookup, persp, hide_face=hide_private_piles, images_dir=images_dir, alt_img_dir=alt_img_dir
            )
            for c in board.main_deck
        ]
        extra_deck_ser = [
            _serialize_card(
                c, card_lookup, persp, hide_face=hide_private_piles, images_dir=images_dir, alt_img_dir=alt_img_dir
            )
            for c in board.extra_deck
        ]

        players_payload[pid] = {
            "player_id": pid,
            "deck_name": board.deck_name,
            "lp": board.lp,
            "deck_searched": board.deck_searched,
            "hand": hand_ser,
            "mmz": mmz_ser,
            "stz": stz_ser,
            "field_zone": field_ser,
            "counts": {
                "main_deck": len(board.main_deck),
                "extra_deck": len(board.extra_deck),
                "gy": len(board.gy),
                "banished": len(board.banished),
                "hand": len(board.hand),
            },
            "gy_top": gy_ser[0] if gy_ser else None,
            "banished_top": banished_ser[0] if banished_ser else None,
            "piles": {
                Zone.MAIN_DECK.value: main_deck_ser,
                Zone.EXTRA_DECK.value: extra_deck_ser,
                Zone.GY.value: gy_ser,
                Zone.BANISHED.value: banished_ser,
            },
        }

    emz_ser = [
        _serialize_card(c, card_lookup, persp, hide_face=False, images_dir=images_dir, alt_img_dir=alt_img_dir)
        if c is not None
        else None
        for c in st.emz
    ]

    excavated_payload: Optional[Dict[str, Any]] = None
    if excavated_cards and excavated_player:
        excavated_payload = {
            "player": excavated_player,
            "cards": [
                _serialize_card(
                    c, card_lookup, persp, hide_face=False, images_dir=images_dir, alt_img_dir=alt_img_dir
                )
                for c in excavated_cards
            ],
        }

    return {
        "turn": st.turn,
        "active_player": st.active_player,
        "phase": st.phase.value,
        "phase_order": [ph.value for ph in PHASE_ORDER],
        "phase_labels": {ph.value: PHASE_SHORT[ph] for ph in PHASE_ORDER},
        "phase_names": {ph.value: PHASE_NAMES[ph] for ph in PHASE_ORDER},
        "is_solo": st.is_solo,
        "perspective": persp,
        "top_player": top_player,
        "bottom_player": bottom_player,
        "can_undo": engine.can_undo,
        "can_redo": engine.can_redo,
        "last_coin": st.last_coin,
        "last_die": st.last_die,
        "selected_id": selected_id,
        "emz": emz_ser,
        "players": players_payload,
        "excavated": excavated_payload,
        "log": [
            {
                "turn_label": entry.turn_label,
                "message": entry.message_for(viewer),
                "actor": entry.actor,
            }
            for entry in st.log[:120]
        ],
    }
