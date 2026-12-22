"""The last choices of the pages before the web app (``data/ui_state.json``), taken over once.

A choice made in the web app always wins. What is not taken over, and why: ``docs/Settings.md``. The scan page's own
settings are taken over by ``scan_session.py``.
"""

from __future__ import annotations

import logging
import os
from typing import Any, Dict, Mapping, Optional, Sequence, Tuple

from src.core import persistence as persistence_module
from src.core.config import config_manager
from src.core.persistence import persistence
from src.services import preferences

logger = logging.getLogger(__name__)

# The pages remembered the collection each for itself; the one of the main pages counts first.
COLLECTIONS = ("collection_selected_file", "last_collection", "bulk_selected_collection", "storage_selected_file",
               "deck_builder_last_collection", "import_last_collection")
SORTS = {"Name": "name", "ATK": "attack", "DEF": "defense", "Level": "level", "Newest": "newest", "Price": "price", "Quantity": "copies",
         "Set Code": "set_code", "Position": "position"}
LISTS = {  # choice of the web app: the old order, whether it was descending, and which orders the list has
    "add.sort": ("bulk_library_sort_by", "bulk_library_sort_desc", SORTS),
    "deck_search.sort": ("deck_builder_sort_by", "deck_builder_sort_desc", SORTS),
    "storage.sort": ("storage_detail_sort_by", "storage_detail_sort_desc", SORTS),
    "storages.sort": ("storage_sort_by", "storage_sort_desc", {"Name": "name", "Count": "copies"}),
    "catalog.order_printings": ("db_editor_sort_by", "db_editor_sort_descending", SORTS),
}
# In the web app "-" is descending, but in the deck search it is "the other way round than usual" (`sortOf` in AddCards.tsx).
USUALLY_DOWN = ("attack", "defense", "level", "newest", "price", "copies")


def _text(value: Any, longest: int = 200) -> Optional[str]:
    return value if isinstance(value, str) and value.strip() and len(value) <= longest else None


def _flag(value: Any) -> Optional[bool]:
    return value if isinstance(value, bool) else None


def _order(old: Mapping[str, Any], by: str, down: str, orders: Mapping[str, str], start: Tuple[str, bool] = ("Name", False)) -> Optional[str]:
    """``start``: what held on the old page until somebody chose; it wrote down only the half that was changed."""
    if by not in old and down not in old:
        return None
    name = orders.get(_text(old.get(by, start[0])) or "")
    return name and ("-" if old.get(down, start[1]) is True else "") + name


def _from_usual(order: Optional[str]) -> Optional[str]:
    if order and order.removeprefix("-") in USUALLY_DOWN:
        return order[1:] if order.startswith("-") else f"-{order}"
    return order


def _known(choices: Mapping[str, Any]) -> Dict[str, Any]:
    return {name: value for name, value in choices.items() if value is not None}


def translated(old: Mapping[str, Any], collections: Sequence[str], card_language: str) -> Dict[str, Any]:
    """The old choices in the words of ``data/preferences.json``. What nobody chose, or nobody understands, is left out."""
    deck, folder = _text(old.get("deck_builder_last_deck")), _text(old.get("deck_builder_last_deck_group")) or "main"
    language = _text(old.get("bulk_default_lang"), 8) or (card_language if card_language.lower() != "en" else None)
    choices = {name: _order(old, *which) for name, which in LISTS.items()}
    choices["deck_search.sort"] = _from_usual(choices["deck_search.sort"])
    choices["add_collection.sort"] = _order(old, "bulk_collection_sort_by", "bulk_collection_sort_desc", SORTS, ("Newest", True))
    # "Newest" was the newest change in the collection, and the newest card everywhere else.
    cards_order = _order(old, "collection_sort_by", "collection_sort_descending", {**SORTS, "Newest": "changed"})
    found = {
        "collection": next((old[key] for key in COLLECTIONS if _text(old.get(key)) in collections), None),
        "cards": _known({
            "owned": _flag(old.get("collection_only_owned")),
            "view": {"consolidated": "cards", "collectors": "printings"}.get(_text(old.get("collection_view_scope")) or ""),
            "look": {"grid": "tiles", "list": "list"}.get(_text(old.get("collection_view_mode")) or ""),
            "sort": cards_order,
        }),
        "new_copies": _known({
            "language": language and language.upper(), "condition": _text(old.get("bulk_default_cond"), 40),
            "first_edition": _flag(old.get("bulk_default_first")), "storage": _text(old.get("bulk_default_storage")),
        }),
        "decks": _known({"banlist": _text(old.get("deck_builder_last_banlist"), 80)}),
        "choices": _known({
            **choices,
            "catalog.look": {"grid": "tiles", "list": "list"}.get(_text(old.get("db_editor_view_mode")) or ""),
            "deck_search.owned": _flag(old.get("deck_builder_only_owned")),
            "decks.last": deck and ("" if folder == "main" else f"{folder}/") + deck.removesuffix(".ydk") + ".ydk",
            "scan.update": [part for part, key in (("language", "lang"), ("condition", "cond"), ("storage", "storage"))
                            if old.get(f"scan_update_apply_{key}") is True] or None,
        }),
    }
    return {name: value for name, value in found.items() if value}


def take_over() -> None:
    """At the start. Nothing happens without choices of the older pages, or if they were taken over before."""
    if not os.path.exists(os.path.join(persistence_module.DATA_DIR, "ui_state.json")):
        return
    old = persistence.load_ui_state()
    if isinstance(old, dict) and old:
        found = translated(old, persistence.list_collections(), config_manager.get_language() or "en")
        if preferences.add_older(found):
            logger.info("The last choices of the older pages were taken over: %s", ", ".join(sorted(found)) or "none")
