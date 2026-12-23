"""The questions to the helper: a small language model that sees pictures and reads small print that is blurred.

It looks only at what the normal reading left open, and reads freely. A code counts if it is one of the card already
recognised, small misreadings aside, and no other one is nearly as close. Then it is asked once more, between that code and
others that look like it; this can only refuse. Of the edition only "1st Edition" counts, never that there is none.
Measured on 168 recorded pictures: 12 of 37 open codes, none wrong, nor where the right code was taken away.

Of a card that was not recognised at all it reads name and code off the whole picture. What that is worth the session decides:
without a second sign the name is only shown for a person to confirm.

Nothing here knows how the model runs: ``ask(picture, question, most_words)`` gives its answer.
"""
import random
import re
from dataclasses import dataclass
from typing import Callable, List, Optional, Sequence, Tuple

from .catalog import nearest
from .edition import says_first, says_other

Ask = Callable[[bytes, str, int], str]

_READ_NAME = ("The picture shows a Yu-Gi-Oh! card. Write down exactly the name of the card as it is printed at its top, letter by "
              "letter, in the language of the card. If there is no such card or the name cannot be read, write only UNREADABLE.")
_READ_CODE_ON_CARD = ("The picture shows a Yu-Gi-Oh! card. Its set code is printed in very small letters below the right corner of the "
                      "artwork: some letters or digits, a hyphen, then more letters and digits. Write down exactly the set code you "
                      "see, character by character. If it cannot be read, write only UNREADABLE.")
_READ_CODE = ("The picture shows the part of a Yu-Gi-Oh! card where its set code is printed in very small letters: some letters or "
              "digits, a hyphen, then more letters and digits. Write down exactly the set code you see, character by character. If it "
              "cannot be read, write only UNREADABLE.")
LONGEST = 70                            # of a name; what is longer is a sentence from the text of the card
_CHOOSE_CODE = ("The picture shows the part of a Yu-Gi-Oh! card where its set code is printed in very small letters. Which of these is "
                "printed there?\n{}\nAnswer with one letter only.")
_NO_CODE = "none of these, or it cannot be read"
_READ_EDITION = ("The picture shows a strip of a Yu-Gi-Oh! card. A small line about the edition may be printed in it, or a number, or "
                 "nothing. Write down exactly all text you see, character by character. If there is no text, write only NOTHING. If it "
                 "cannot be read, write only UNREADABLE.")
_CHOOSE_EDITION = ("The picture shows a strip of a Yu-Gi-Oh! card. Which line about the edition is printed in it?\n{}\n"
                   "Answer with one letter only.")
_IS_FIRST = '"1st Edition" (or "1. Auflage", "1re Edition", "1a Edizione")'
_OTHER_EDITIONS = ('"Limited Edition" or "Duel Terminal"', "no line about an edition", "something that cannot be read")


@dataclass(frozen=True)
class Question:
    """What is open on one card, with pictures of the places where it is printed. A later one replaces an earlier one."""
    item_id: str
    card_id: int
    code: Optional[bytes] = None        # JPEG, or None: the code is not asked
    codes: Tuple[str, ...] = ()         # all that the card can have
    edition: Tuple[bytes, ...] = ()     # both places, or none: the edition is not asked
    whole: Optional[bytes] = None       # the whole picture, only of a card that was not recognised; then card_id is 0

    def __bool__(self) -> bool:
        """False: nothing is open any more."""
        return bool(self.code or self.edition or self.whole)


@dataclass(frozen=True)
class Answer:
    item_id: str
    card_id: int
    code: Optional[str] = None
    first_edition: bool = False         # False says nothing
    name: Optional[str] = None          # as read, of a card that was not recognised; then the code is as read, too

    def __bool__(self) -> bool:
        return bool(self.code or self.first_edition or self.name)


def answer(question: Question, ask: Ask) -> Answer:
    if question.whole:
        name = _line(ask(question.whole, _READ_NAME, 40))
        return Answer(question.item_id, 0, _line(ask(question.whole, _READ_CODE_ON_CARD, 24)) if name else None, name=name)
    code = _code(question.code, question.codes, ask) if question.code else None
    return Answer(question.item_id, question.card_id, code, _first_edition(question.edition, ask))


def _line(text: str) -> Optional[str]:
    line = next(iter(text.strip().splitlines()), "").strip()
    return line if line and "UNREADABLE" not in line.upper() and len(line) <= LONGEST else None


def _code(picture: bytes, codes: Sequence[str], ask: Ask) -> Optional[str]:
    lines = ask(picture, _READ_CODE, 24).strip().splitlines()
    code = nearest(lines[0], codes) if lines else None
    return code if code and _choice(picture, _CHOOSE_CODE, [code, *look_alikes(code), _NO_CODE], ask) == code else None


def _first_edition(pictures: Sequence[bytes], ask: Ask) -> bool:
    read = [ask(picture, _READ_EDITION, 32) for picture in pictures]
    if any(map(says_other, read)):
        return False
    return any(says_first(text) and _choice(picture, _CHOOSE_EDITION, [_IS_FIRST, *_OTHER_EDITIONS], ask) == _IS_FIRST
               for text, picture in zip(read, pictures))


def _choice(picture: bytes, question: str, options: List[str], ask: Ask) -> Optional[str]:
    """In a mixed order, the same for the same question: a model likes the first answer a little."""
    options = list(options)
    random.Random(options[0]).shuffle(options)
    text = ask(picture, question.format("\n".join(f"{chr(65 + at)}) {option}" for at, option in enumerate(options))), 2)
    letter = text.strip(" ().:*\"\n")[:1].upper()
    at = ord(letter) - 65 if letter else -1
    return options[at] if 0 <= at < len(options) else None


_DIGIT = dict(zip("0123456789", "8778165130"))
_LETTER = dict(zip("ABCDEFGHIKLMNOPRSTUVXYZ", "MRGOFPCNTRTNMCRP5LOYKV2"))


def look_alikes(code: str) -> List[str]:
    """Other codes that are easily taken for this one, whether they exist or not."""
    letters, dash, number = code.partition("-")
    if not dash:
        return []
    found = [f"{letters}-{number[:at]}{_DIGIT[number[at]]}{number[at + 1:]}" for at in range(len(number) - 1, max(-1, len(number) - 4), -1)
             if number[at] in _DIGIT]
    if number[-1:].isdigit():
        found.append(f"{code[:-1]}{(int(code[-1]) + 1) % 10}")
    if letters:
        found.append(f"{letters[:-1]}{_LETTER.get(letters[-1]) or _DIGIT.get(letters[-1], 'X')}-{number}")
    regional = re.fullmatch(r"([A-Z]{2})(\d+)", number)
    regions = (("DE", "FR") if regional[1] == "EN" else ("EN",)) if regional else ("EN", "E") if number.isdigit() else ("",)
    found += [f"{letters}-{region}{regional[2] if regional else number.lstrip('EGFISP')}" for region in regions]
    return [one for one in dict.fromkeys(found) if one != code][:7]
