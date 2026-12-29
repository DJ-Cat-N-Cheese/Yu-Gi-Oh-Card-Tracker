"""Edition, condition, language and rarity as lists and tables write them. What is not known stays unknown."""

from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass, field
from typing import Dict, List, Optional, Tuple

from src.core import rarities
from src.services.importers.models import _CONDITION_ALIASES, _LANGUAGE_ALIASES, _VALID_CONDITIONS_BY_LOWER

FIRST, UNLIMITED, LIMITED = "1st Edition", "Unlimited", "Limited Edition"

_EDITIONS = {
    FIRST: ("1st", "1st edition", "1st ed", "1 ed", "1ed", "1e", "first", "first edition", "first ed", "1 edition", "1 auflage", "1auflage",
            "erstauflage", "erste auflage", "1ere edition", "1re edition", "1a edizione", "1a edicion", "1ra edicion"),
    UNLIMITED: ("unlimited", "unlimited edition", "unlimited ed", "unl", "unl edition", "unlimitiert", "unlimitierte auflage",
                "not 1st edition", "non 1st edition", "no 1st edition", "not first edition", "not 1st", "non 1st", "no 1st"),
    LIMITED: ("limited", "limited edition", "limited ed", "lim ed", "limitiert", "limitierte auflage"),
}
_EDITION_OF = {words: edition for edition, spellings in _EDITIONS.items() for words in spellings}


def _words(text: str) -> List[str]:
    """``"1.Auflage"`` -> ``["1", "auflage"]``: case, accents, dots, dashes and underscores do not count."""
    plain = "".join(c for c in unicodedata.normalize("NFKD", text.casefold()) if not unicodedata.combining(c))
    return re.sub(r"[.\-_]", " ", plain).split()


def _key(text: str) -> str:
    return " ".join(_words(text))


_CONDITION_OF = {_key(name): value for name, value in {**_CONDITION_ALIASES, **_VALID_CONDITIONS_BY_LOWER}.items()}
_LANGUAGE_OF = {_key(name): value for name, value in _LANGUAGE_ALIASES.items()}


def _meaning(words: str) -> Optional[Tuple[str, str]]:
    for what, known in (("edition", _EDITION_OF), ("condition", _CONDITION_OF), ("language", _LANGUAGE_OF)):
        if words in known:
            return what, known[words]
    rarity = rarities.find(words)
    return ("rarity", rarity.name) if rarity else None


def _meanings(part: str) -> Optional[List[Tuple[str, str]]]:
    """Everything one part says, e.g. ``"NM 1st Edition DE"``; None if any word of it is unknown."""
    rarity = rarities.find(part)
    words, found, start = _words(part), [], 0
    while start < len(words):
        for end in range(len(words), start, -1):
            meaning = _meaning(" ".join(words[start:end]))
            if meaning:
                found.append(meaning)
                start = end
                break
        else:
            return [("rarity", rarity.name)] if rarity else None
    return found


# Words that stand beside a trait and are none: "1st signed" says the edition, and "signed" is reported.
_BESIDE = {"signed", "signiert", "altered", "inked", "misprint", "playset", "proxy"}


@dataclass
class Said:
    """``condition``, ``edition`` and the others are None if nothing was said, or two different things were."""

    condition: Optional[str] = None
    edition: Optional[str] = None
    language: Optional[str] = None
    rarity: Optional[str] = None
    unknown: List[str] = field(default_factory=list)
    twice: List[str] = field(default_factory=list)  # one note for each thing that was said in two ways


def read_traits(texts: List[str]) -> Said:
    """``["NM, 1st Edition", "DE"]``: each text is the content of one pair of brackets, or of one cell."""
    said, found = Said(), {}  # type: Said, Dict[str, List[str]]
    for text in texts:
        for part in filter(None, (part.strip() for part in re.split(r"[,;|/]", text))):
            meanings = _meanings(part)
            if meanings is None:
                words = _words(part)
                beside = [word for word in words if word in _BESIDE]
                meanings = _meanings(" ".join(w for w in words if w not in _BESIDE)) if 0 < len(beside) < len(words) else None
                if meanings is not None:
                    said.unknown.append(" ".join(beside))
            if meanings is None:
                said.unknown.append(part)
                continue
            for what, value in meanings:
                if value not in found.setdefault(what, []):
                    found[what].append(value)
    for what, values in found.items():
        if len(values) == 1:
            setattr(said, what, values[0])
        else:
            said.twice.append(f"The file says both {' and '.join(values)}; neither is taken.")
    return said


def editions_in(text: str) -> List[str]:
    """The editions that a cell of an edition column names, also among other words ("1st Edition Holofoil")."""
    words, found, start = _words(text), [], 0
    while start < len(words):
        for end in range(len(words), start, -1):
            edition = _EDITION_OF.get(" ".join(words[start:end]))
            if edition:
                if edition not in found:
                    found.append(edition)
                start = end
                break
        else:
            start += 1
    return found
