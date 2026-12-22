"""Sellers: who the orders are from, and what is known about them. Only the name on the order, never an address."""

from __future__ import annotations

import re
import unicodedata


def plain_name(name: str) -> str:
    """The same for "Karten-Haus" and "kartenhaus": only letters and digits. An idea of who could be the same, no proof."""
    folded = unicodedata.normalize("NFKD", name).casefold()
    return re.sub(r"[\W_]+", "", "".join(c for c in folded if not unicodedata.combining(c))) or name.strip()


def same_seller(one: str, other: str) -> bool:
    return plain_name(one) == plain_name(other)
