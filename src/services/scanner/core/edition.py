"""What a read line says about the edition, in the languages of the cards and with small misreadings.

One list for every reader. The word before "Edition" or "Auflage" decides, never that word alone. The language of the
line is not told: it says nothing about the card.
"""
import re
import unicodedata
from typing import Iterable, Iterator, List

_EDITION, _AUFLAGE = ("edition", "edizione", "edicion", "edicao"), ("auflage",)
_LIMITED = ("limited", "unlimited", "limitierte", "limitee", "limitata", "limitada")

# The whole "1st" must be there. A lone stroke may be what is left of "Limited", so it does not count, and only "1st"
# itself may be read with a letter for the digit. "1." is German; before "Edition" it may be the end of a number.
# Readers also take the small raised "st" for a "°" or an "a": right on all twelve recorded cards where that happened.
_FIRST = tuple((re.compile(rf"(?<![a-z0-9]){mark}\s*\.?\s*([a-z0-9|!]+)"), words) for mark, words in (
    (r"[1il|!]\s?(?:s[tf7]|5t)", _EDITION), (r"1\s?(?:[ei]?re|er|e)", _EDITION), (r"1\s?[ao]", _EDITION),
    (r"1(?=\s?[.,]|\s)\s?,?", _AUFLAGE)))
_WORD = re.compile(r"[a-z0-9|!]+")
_LOOK_ALIKE = str.maketrans("l1|!05", "iiiios")
# Signs of another line, also where only a part of it was read. "Speed Duel" under the picture names the game.
_OTHER = re.compile(r"[il1]{1,2}[mrn]{1,3}[il1]t|(?<!d )(?<!d)du[ea]l|term[il1]n")
_DUEL_TERMINAL = re.compile(r"\bduei\s*terminai\b")


def _plain(text: str) -> str:
    """Small letters without accents: "1ª Edição" is "1a edicao"."""
    parts = unicodedata.normalize("NFKD", text.replace("°", "o"))
    return "".join(char for char in parts if not unicodedata.combining(char)).lower()


def _is(word: str, wanted: Iterable[str]) -> bool:
    """One of these words, with at most one letter wrong, missing or too much, look-alikes aside. Never the first one
    missing or wrong: that may be the end of the word before."""
    word = word.translate(_LOOK_ALIKE)
    return any(word[0] == other[0] and _one_apart(word, other) for other in (one.translate(_LOOK_ALIKE) for one in wanted))


def _one_apart(one: str, other: str) -> bool:
    if len(one) > len(other):
        one, other = other, one
    if len(other) - len(one) > 1:
        return False
    at = next((i for i, (a, b) in enumerate(zip(one, other)) if a != b), len(one))
    return one[at + (len(one) == len(other)):] == other[at + 1:]


def says_first(text: str) -> bool:
    """The line of a first edition, in full: "1st Edition", "1. Auflage", "1re Édition", "1ª Edizione" and so on."""
    plain = _plain(text)
    return any(_is(found[1], words) for line, words in _FIRST for found in line.finditer(plain))


def says_other(text: str) -> bool:
    """Any sign of another line, such as "Limited Edition" or "Duel Terminal". It only stops a first edition."""
    plain = _plain(text)
    words = _WORD.findall(plain)
    return (bool(_OTHER.search(plain)) or any(_is(word, _LIMITED) for word in words)
            or any(_is(one, _EDITION) and _begins(after, _LIMITED) for one, after in zip(words, words[1:])))


def _begins(word: str, wanted: Iterable[str]) -> bool:
    """The first two letters or more of one of these words. A first edition has nothing after its word."""
    if len(word) < 2 or word[0] not in "lu":   # "Edition 11" is followed by a number
        return False
    word = word.translate(_LOOK_ALIKE)
    return any(other.translate(_LOOK_ALIKE).startswith(word) for other in wanted)


def says_limited(text: str) -> bool:
    """Another line in full: both words, in either order."""
    words: List[str] = _WORD.findall(_plain(text))
    pairs: Iterator = zip(words, words[1:])
    return bool(_DUEL_TERMINAL.search(_plain(text).translate(_LOOK_ALIKE))) or any(
        _is(a, _LIMITED) and _is(b, (*_EDITION, *_AUFLAGE)) or _is(a, _EDITION) and _is(b, _LIMITED) for a, b in pairs)
