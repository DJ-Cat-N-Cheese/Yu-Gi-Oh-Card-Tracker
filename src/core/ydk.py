"""Reading ``.ydk`` text. Every reader uses this, so they all see the same cards."""

from __future__ import annotations

import re
from typing import Dict, List, Optional

SECTIONS = ("main", "extra", "side")
MAX_CARD_ID = 2**31


def card_id(line: str) -> Optional[int]:
    """The passcode on a line. Anything else, also ``²`` or a number no card can have, is no card."""
    if len(line) > 10 or not (line.isascii() and line.isdigit()):
        return None
    number = int(line)
    return number if 1 <= number <= MAX_CARD_ID else None


def decode(content: bytes) -> str:
    """The text of a file. Only comments can have other letters than ASCII, so an old encoding does no harm."""
    if b"\0" in content:
        raise ValueError("This is not a deck file, or it is stored as UTF-16 instead of UTF-8")
    try:
        return content.decode("utf-8-sig")
    except UnicodeDecodeError:
        return content.decode("latin-1")


def read_sections(text: str) -> Dict[str, List[int]]:
    """The cards by section. A line that is not a card is skipped."""
    sections: Dict[str, List[int]] = {name: [] for name in SECTIONS}
    current = "main"
    for raw in re.split(r"[\r\n]", text):  # splitlines() also ends a line at characters a comment can have
        line = raw.strip()
        if line.startswith("#"):
            current = next((name for name in SECTIONS if name in line.lower()), current)
        elif line.startswith("!"):
            current = "side" if "side" in line.lower() else current
        else:
            card = card_id(line)
            if card is not None:
                sections[current].append(card)
    return sections
