"""OCR confusion corrections against the catalog (#666).

OCR confuses look-alike glyphs: 5/S, 1/I/L, 0/O/D/Q, 8/B, 2/Z, 6/G, 7/T and E/F in
regions. A misread print code or passcode is corrected only through the
catalog, and only when the answer is unique:

* the read exists and no confusion variant exists -> unchanged;
* the read is not in the catalog, exactly one variant is -> corrected (recorded);
* the read and another variant both exist, or several variants exist ->
  ambiguous: review, offering every existing option;
* nothing exists -> unchanged.

Variants are generated at every position (bounded to MAX_EDITS
look-alike changes) and kept only if the catalog has them: special products use
numbers such as ``ENS13`` or ``ENSE1``, so no position is assumed to be a digit.
The usual shape only orders the options for display. A correction is evidence like
any other read: it never raises confidence or auto-accepts on its own.
"""
from __future__ import annotations

import itertools
import re
from dataclasses import dataclass, field
from typing import Callable, Dict, Iterable, List, Optional, Tuple

# Look-alike glyphs, both ways, at every position. Real codes break the usual
# PREFIX-EN000 shape (2-Player/Speed Duel "ENS13", "ENSE1", "ENSP1", "EN10K", ...), so
# no position is excluded: only the catalog decides which variants are real.
PAIRS: Tuple[Tuple[str, str], ...] = (
    ("5", "S"), ("1", "I"), ("1", "L"), ("0", "O"), ("0", "D"), ("0", "Q"), ("8", "B"),
    ("2", "Z"), ("6", "G"), ("7", "T"), ("E", "F"),
)
LOOKALIKE: Dict[str, Tuple[str, ...]] = {}
for _a, _b in PAIRS:
    LOOKALIKE[_a] = LOOKALIKE.get(_a, ()) + (_b,)
    LOOKALIKE[_b] = LOOKALIKE.get(_b, ()) + (_a,)

MAX_EDITS = 2  # at most two glyphs changed per token
MAX_VARIANTS = 512

USUAL_CODE = re.compile(r"^[A-Z0-9]{2,6}-[A-Z]{2}[0-9]{3}$")  # ranking prior only, never a filter


@dataclass
class Correction:
    kind: str  # "code" or "passcode"
    read: str
    status: str  # "exact", "corrected", "ambiguous", "unknown"
    value: Optional[str] = None  # the token to use (corrected or the read)
    options: List[str] = field(default_factory=list)  # every existing token considered

    def as_dict(self) -> dict:
        return {"kind": self.kind, "read": self.read, "status": self.status,
                "value": self.value, "options": self.options}


def _variants(token: str) -> List[str]:
    """Every token reachable by changing 1..MAX_EDITS look-alike glyphs (any position), stable order."""
    slots = [(i, alt) for i, ch in enumerate(token) for alt in LOOKALIKE.get(ch, ())]
    out: List[str] = []
    seen = {token}
    for n in range(1, MAX_EDITS + 1):
        for combo in itertools.combinations(slots, n):
            if len({i for i, _ in combo}) < n:
                continue
            chars = list(token)
            for i, alt in combo:
                chars[i] = alt
            v = "".join(chars)
            if v not in seen:
                seen.add(v)
                out.append(v)
                if len(out) >= MAX_VARIANTS:
                    return out
    return out


def _rank(options: List[str], read: str) -> List[str]:
    """Order for display: the read first, then the usual code shape, then fewer edits."""
    def key(v):
        return (v != read, not USUAL_CODE.match(v), sum(x != y for x, y in zip(v, read)), v)
    return sorted(options, key=key)


def _decide(kind: str, read: str, variants: Iterable[str], exists: Callable[[str], bool]) -> Correction:
    existing = _rank([v for v in variants if exists(v)], read)
    if exists(read):
        if existing:
            return Correction(kind, read, "ambiguous", read, [read] + existing)
        return Correction(kind, read, "exact", read, [read])
    if len(existing) == 1:
        return Correction(kind, read, "corrected", existing[0], existing)
    if existing:
        return Correction(kind, read, "ambiguous", None, existing)
    return Correction(kind, read, "unknown", read, [])


def correct_code(read: str, exists: Callable[[str], bool]) -> Correction:
    """Resolve a print-code read (e.g. ``SHVI-DEO11``) against ``exists`` (catalog membership)."""
    read = read.strip().upper()
    return _decide("code", read, _variants(read), exists)


def correct_passcode(read: str, exists: Callable[[int], bool]) -> Correction:
    """Resolve an 8-character passcode read; only all-digit variants can be real passcodes."""
    read = read.strip().upper()

    def known(token: str) -> bool:
        return len(token) == 8 and token.isdigit() and exists(int(token))

    return _decide("passcode", read, _variants(read), known)


PASSCODE_LIKE = re.compile(r"\b[0-9A-Z]{8}\b")
CODE_LIKE = re.compile(r"\b[A-Z0-9]{2,6}-[A-Z0-9]{2,6}\b")


def correct_text(text: str, code_exists: Callable[[str], bool],
                 passcode_exists: Callable[[int], bool]) -> List[Correction]:
    """Every code- or passcode-shaped token in ``text``, resolved (exact ones included)."""
    text = text.upper()
    out = []
    for token in sorted(set(CODE_LIKE.findall(text))):
        out.append(correct_code(token, code_exists))
    for token in sorted(set(PASSCODE_LIKE.findall(text))):
        if sum(c.isdigit() for c in token) >= 8 - MAX_EDITS:  # a word is not a passcode read
            out.append(correct_passcode(token, passcode_exists))
    return out
