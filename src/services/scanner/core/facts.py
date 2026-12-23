"""What a card says besides its title and text: kind, type line, ATK, DEF, Link Rating, pieces of its code and passcode.

Read from the lines that are there anyway. A contradiction weighs a card down and never rules it out: one misread
character is common in this print size.
"""
import re
import unicodedata
from collections import defaultdict
from dataclasses import dataclass
from typing import Dict, FrozenSet, List, Optional, Sequence, Set, Tuple

import numpy as np
from rapidfuzz import fuzz, process

# As printed in EN, DE, FR, IT, SP and PT. The first word of each line is the catalogue's, in every language.
_WORDS = """
Aqua|Aqua|Aqua|Acqua|Aqua|Aqua
Beast|Ungeheuer|Bête|Bestia|Bestia|Besta
Beast-Warrior|Ungeheuer-Krieger|Bête-Guerrier|Guerriero-Bestia|Guerrero-Bestia|Besta-Guerreira
Creator God|Schöpfergott|Dieu Créateur|Divinità Creatrice|Dios Creador|Deus Criador
Cyberse|Cyberse|Cyberse|Cyberso|Ciberso|Ciberso
Dinosaur|Dinosaurier|Dinosaure|Dinosauro|Dinosaurio|Dinossauro
Divine-Beast|Göttliches Ungeheuer|Bête Divine|Divinità-Bestia|Bestia Divina|Besta Divina
Dragon|Drache|Dragon|Drago|Dragón|Dragão
Fairy|Fee|Elfe|Fata|Hada|Fada
Fiend|Unterweltler|Démon|Demone|Demonio|Demônio
Fish|Fisch|Poisson|Pesce|Pez|Peixe
Illusion|Illusion|Illusion|Illusione|Ilusión|Ilusão
Insect|Insekt|Insecte|Insetto|Insecto|Inseto
Machine|Maschine|Machine|Macchina|Máquina|Máquina
Plant|Pflanze|Plante|Pianta|Planta|Planta
Psychic|Psi|Psychique|Psichico|Psíquico|Psíquico
Pyro|Pyro|Pyro|Pyro|Piro|Piro
Reptile|Reptil|Reptile|Rettile|Reptil|Réptil
Rock|Fels|Rocher|Roccia|Roca|Rocha
Sea Serpent|Seeschlange|Serpent de Mer|Serpente Marino|Serpiente Marina|Serpente Marinha
Spellcaster|Hexer|Magicien|Incantatore|Lanzador de Conjuros|Mago
Thunder|Donner|Tonnerre|Tuono|Trueno|Trovão
Warrior|Krieger|Guerrier|Guerriero|Guerrero|Guerreiro
Winged Beast|Geflügeltes Ungeheuer|Bête Ailée|Bestia Alata|Bestia Alada|Besta Alada
Wyrm|Wyrm|Wyrm|Wyrm|Wyrm|Wyrm
Zombie|Zombie|Zombie|Zombie|Zombi|Zumbi
FUSION|FUSION|FUSION|FUSIONE|FUSIÓN|FUSÃO
SYNCHRO|SYNCHRO|SYNCHRO|SYNCHRO|SINCRONÍA|SINCRO
XYZ|XYZ|XYZ|XYZ|XYZ|XYZ
LINK|LINK|LIEN|LINK|ENLACE|LINK
RITUAL|RITUAL|RITUEL|RITUALE|RITUAL|RITUAL
PENDULUM|PENDEL|PENDULE|PENDULUM|PÉNDULO|PÊNDULO
"""


def _plain(text: str) -> str:
    text = unicodedata.normalize("NFKD", text.replace("ß", "ss")).encode("ascii", "ignore").decode()
    return re.sub(r"[^a-z]", "", text.lower().translate(str.maketrans("0158", "oisb")))


_KINDS = ("FUSION", "SYNCHRO", "XYZ", "LINK", "RITUAL", "PENDULUM")
_MEANS: Dict[str, str] = {}
for _row in _WORDS.split("\n"):
    for _word in filter(None, _row.split("|")):
        _MEANS.setdefault(_plain(_word), _row.split("|")[0])
_OTHERS = {_plain(word): kind for kind, texts in (
    ("spell", ("Spell Card", "Magic Card", "Zauberkarte", "Magiekarte", "Carte Magie", "Carta Magia", "Carta Mágica",
               "Carta de Magia")),
    ("trap", ("Trap Card", "Fallenkarte", "Carte Piège", "Carta Trappola", "Carta de Trampa", "Carta de Armadilha")),
) for word in texts}
_DIGITS = str.maketrans("OoQDIlLi|!SsBZz¿", "0000111111558227")
_VALUES = re.compile(r"[AÀÁ4]T[KXN]\W{0,3}(.{0,9}?)\s*(?:[DO0][EÆ][FE]\W{0,2}(.{0,8})|L[I1]N[KX]\W{0,3}(\w)|$)")


@dataclass(frozen=True)
class Facts:
    """What the catalogue has. ``None`` where the card has no such value, ``-1`` where it is printed as ``?``."""
    kind: str = ""                              # "monster", "spell" or "trap"
    race: str = ""
    kinds: FrozenSet[str] = frozenset()         # FUSION, SYNCHRO, ...
    attack: Optional[int] = None
    defense: Optional[int] = None
    link: Optional[int] = None


@dataclass(frozen=True)
class Read:
    """What the lines say. Several readings of one value are possible: a slash is often taken for a 1."""
    kind: str = ""
    race: str = ""
    kinds: FrozenSet[str] = frozenset()
    attack: Tuple[str, ...] = ()
    defense: Tuple[str, ...] = ()
    link: str = ""

    def __bool__(self) -> bool:
        return bool(self.kind or self.race or self.attack or self.defense or self.link)


def facts_of(record) -> Facts:
    kind = (record.type or "").lower()
    if "monster" not in kind:
        return Facts("spell" if "spell" in kind else "trap" if "trap" in kind else "")
    kinds = frozenset(one for one in _KINDS if one.lower() in kind)
    link = getattr(record, "linkval", None) if "LINK" in kinds else None
    return Facts("monster", getattr(record, "race", None) or "", kinds, getattr(record, "atk", None),
                 None if "LINK" in kinds else getattr(record, "def_", None), link)


def _numbers(text: str) -> Tuple[str, ...]:
    """The ways to read a value. ``/`` is often read as ``1`` or ``I``, and a gap may be part of the number."""
    if "?" in text and not re.search(r"\d", text):
        return ("?",)
    if not re.search(r"\d|O", text):
        return ()                               # nothing but the slash
    digits = re.sub(r"\D", "", text.translate(_DIGITS))[:5]
    ways = [digits, digits[1:] if digits[:1] == "1" else ""]
    return tuple(way.lstrip("0") or "0" for way in dict.fromkeys(ways) if way and len(way.lstrip("0")) <= 4)


def read_facts(lines: Sequence[str]) -> Read:
    kind = race = link = word = ""
    kinds, attack, defense = set(), (), ()
    for line in lines:
        values = _VALUES.search(line.strip())
        if values and len(line) < 40 and values.start() < 6:
            attack = attack or _numbers(values[1])
            defense = defense or _numbers(values[2] or "")
            link = link or re.sub(r"\D", "", (values[3] or "").translate(_DIGITS))
            kind = kind or "monster"
            continue
        if len(line) > 60:
            continue
        other = process.extractOne(_plain(line), list(_OTHERS), scorer=fuzz.ratio, score_cutoff=80)
        if other:
            word = word or _OTHERS[other[0]]
            continue
        parts = [_plain(part) for part in re.split(r"[/|\\]", line.strip(" []()|"))]
        if len(parts) < 2 and not line.strip().startswith(("[", "I", "(", "{")):
            continue
        found = []
        for part in parts:
            hit = process.extractOne(part, list(_MEANS), scorer=fuzz.ratio, score_cutoff=78) if len(part) >= 3 else None
            if hit:
                found.append(_MEANS[hit[0]])
        for one in found:
            if one in _KINDS:
                kinds.add(one)
            elif not race:
                race = one
    if word:
        return Read(word)                       # values and types beside it are another card's
    return Read("monster" if race else kind, race, frozenset(kinds), attack, defense, link)


# How much one piece says, roughly the logarithm of how rare it is among all cards, less what misreadings cost.
_RIGHT, _WRONG = {"kind": 1.5, "race": 4., "kinds": 2.5, "value": 4., "link": 2.}, {
    "kind": -4., "race": -3., "kinds": -1.5, "value": -2.5, "link": -1.5}
_CLOSE = .5                                                     # one character differs, or a part of the value was read
_PLACE, _SET, _NUMBER, _PASSCODE = 8., 3., 2., 8.
_CODE = re.compile(r"(?<![A-Z0-9])([A-Z0-9]{2,4})?-([A-Z]{0,3})([0-9OISB]{3})(?![A-Z0-9])")
_SET_ONLY = re.compile(r"(?<![A-Z0-9])([A-Z0-9]{3,4})-")
_LOOKALIKE = str.maketrans("OQDILSZBG", "000115286")


class FactIndex:
    """Scores every card of the catalogue for what was read. Nothing read: everything scores 0."""

    def __init__(self, facts: Sequence[Facts], places: Dict[Tuple[str, str], Set[int]], passcodes: Dict[int, int]):
        """``places``: set and number -> cards. ``passcodes``: passcode -> card. Cards are positions in ``facts``."""
        self._size = len(facts)
        self._fields = {name: self._group([getattr(one, name) for one in facts])
                        for name in ("kind", "race", "kinds", "attack", "defense", "link")}
        self._sets, self._numbers = defaultdict(set), defaultdict(set)
        self._places = defaultdict(set)
        for (name, number), cards in places.items():
            name, number = name.translate(_LOOKALIKE), number.translate(_LOOKALIKE)[-3:]
            self._sets[name] |= cards
            self._numbers[number] |= cards
            self._places[name, number] |= cards
        self._passcodes = {f"{number:08d}": card for number, card in passcodes.items() if number < 10 ** 8}

    @staticmethod
    def _group(values) -> Dict[object, np.ndarray]:
        found = defaultdict(list)
        for position, value in enumerate(values):
            found[value].append(position)
        return {value: np.array(where, np.int32) for value, where in found.items()}

    def score(self, lines: Sequence[str]) -> np.ndarray:
        read, scores = read_facts(lines), np.zeros(self._size, np.float32)
        for name in ("kind", "race", "kinds"):
            value = getattr(read, name)
            if value:
                self._compare(scores, name, lambda have, value=value: 1. if have == value else 0., name)
        if read.link:
            self._compare(scores, "link", lambda have: 1. if str(have) == read.link else 0., "link")
        for name in ("attack", "defense"):
            ways = getattr(read, name)
            if ways:
                self._compare(scores, name, lambda have, ways=ways: _alike(have, ways), "value")
        self._add_codes(scores, lines)
        return scores

    def _compare(self, scores, name, alike, weight) -> None:
        for have, cards in self._fields[name].items():
            if have is None or have == "":
                continue                        # the catalogue does not say it, or the card has no such value
            fit = alike(have)
            scores[cards] += _RIGHT[weight] if fit == 1. else _CLOSE if fit else _WRONG[weight]

    def _add_codes(self, scores, lines) -> None:
        """Pieces of the set code and of the passcode only ever raise a card: the catalogue can lack a printing."""
        gains: Dict[int, float] = {}
        for line in lines:
            if len(line) > 40:
                continue
            text = line.upper()
            for match in _CODE.finditer(text):
                name, number = (match[1] or "").translate(_LOOKALIKE), match[3].translate(_LOOKALIKE)
                whole = self._places.get((name, number), ())
                for cards, gain in ((whole, _PLACE), (self._sets.get(name, ()), _SET), (self._numbers.get(number, ()), _NUMBER)):
                    for card in cards:
                        gains[card] = max(gain, gains.get(card, 0.))
            for match in _SET_ONLY.finditer(text):
                for card in self._sets.get(match[1].translate(_LOOKALIKE), ()):
                    gains[card] = max(_SET, gains.get(card, 0.))
        for card, gain in gains.items():
            scores[card] += gain
        pieces = {piece for line in lines if len(line) <= 40 for piece in re.findall(r"\d{6,8}", line)}
        for piece in pieces:
            for passcode, card in self._passcodes.items():
                if piece in passcode:
                    scores[card] += _PASSCODE


def _alike(have: int, ways: Sequence[str]) -> float:
    """1 for the same value, something for one that is a misreading away, 0 for another one."""
    have = "?" if have < 0 else str(have)
    if have in ways:
        return 1.
    for way in ways:
        if len(way) == len(have) and sum(a != b for a, b in zip(way, have)) == 1 or have.startswith(way) or (
                way != "?" and have != "?" and len(way) + 1 == len(have) and fuzz.ratio(way, have) > 80):
            return .5
    return 0.
