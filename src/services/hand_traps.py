"""Which cards of the Main Deck are hand traps, decided by the text of the card.

A hand trap can be activated from the hand during the opponent's turn, to answer or disturb what the opponent does.
A card is none if it only summons itself, searches or helps the own field, or if it works from the hand only in the own turn.

The text is read sentence by sentence. One effect has to say all three:

* it uses this card from the hand (:data:`FROM_HAND`),
* it can do so in the opponent's turn (:func:`_in_their_turn`): as a Quick Effect, or because of an event,
* it does something about the opponent (:func:`_answers`).

What the text cannot tell stands in :data:`EXCEPTIONS`, each card with its reason. See ``docs/DeckBuilder.md``.
"""

from __future__ import annotations

import re
from functools import lru_cache
from typing import Any, Dict, List, Optional, Tuple

# Card id -> whether it is a hand trap, and why its text does not say so.
EXCEPTIONS: Dict[int, Tuple[bool, str]] = {
    53318263: (True, "Bahalutiya, the Grand Radiance: comes in the opponent's turn and replaces their hand, told in two far apart sentences"),
    99307040: (True, "Horus the Black Flame Deity: answers a card leaving the field and clears the field when it arrives"),
    97795930: (False, "Phantasm Spiral Assault: only helps an own monster to win the Duel; the opponent is named only as its target"),
    50078320: (True, "Engraver of the Mark: replaces the name the opponent declared, which the text tells only in the next sentence"),
    44330098: (True, "Gorz the Emissary of Darkness: only summons itself, but it answers damage and pays it back"),
    43534808: (True, "Token Collector: only summons itself, and its next effect destroys the Tokens; no word about the opponent"),
}
NEVER = ("fusion", "synchro monster", "synchro tuner", "synchro pendulum", "xyz", "link", "token", "skill")

FROM_HAND = re.compile(
    r"\bdiscard (?:both )?this card"
    r"|\b(?:send|tribute|banish|reveal|return|shuffle|equip|summon|add) (?:both )?this card(?: and [^.;:]{1,60}?)? "
    r"(?:from|in) (?:your|the) (?:hand|gy (?:\([^)]*\) )?or hand|graveyard (?:\([^)]*\) )?or hand)"
    r"|\bsummon this card from the (?:gy|graveyard)[^.;]{0,80}? or hand"
    r"|this card is in your hand"
    r"|(?:discard|banish) 1 [^.;:]{1,60}? and (?:discard )?this card(?! from your (?:gy|graveyard))")
QUICK = re.compile(r"\(quick effect\)|this is a quick effect|either (?:player's )?(?:turn|damage step|battle|main phase|end phase)"
                   r"|(?:during|in) your opponent's (?:turn|main phase|battle phase|end phase|standby phase|draw phase)|during damage calculation")
EVENT = re.compile(r"\b(?:when|if|each time)\b[^:]*?(?:\bopponent(?:'s [^,:]{0,40}?)? (?:normal |special |flip |or |tribute )*"
                   r"(?:summons?|activates?|adds?|draws?|declares?|sets?|attacks?|takes?|would)\b"
                   r"|\b(?:is|are|would be|was|were) (?:normal |special |flip |or |tribute )*"
                   r"(?:summoned|activated|added|sent|destroyed|banished|declared|targeted|tributed|attacked|negated|inflicted)\b"
                   r"|\ba monster declares an attack|\byou (?:would )?take (?:battle |effect |any )?damage\b)|\bstart of the damage step\b")
OWN_TURN = re.compile(r"during your (?:main|battle|end|standby|draw) phase|during your turn|\bwhen you (?:normal|tribute|special|ritual)")
OWN_SIDE = re.compile(r"\b(?:to|in|from) your (?:field|gy|graveyard|hand|deck)\b|\byour [^:]{0,40} is activated")
BATTLE = re.compile(r"damage step|damage calculation|battles?\b|attack")
FROM_HAND_TRAP = re.compile(r"(?<!activated )\bactivate this card from your hand")

OTHERS = r"(?!(?:[^.;:●,]|,(?! (?:and|then|also)\b)){0,70}?(?:\byou control|\b(?:in|from|of) your\b|this card))"  # not something of one's own
# What needs no more words to be an answer, and what only helps the own card if that card has just summoned itself.
STOPS = re.compile(
    r"\bnegate|\bneither player|\bcards cannot be|\bany card sent|\bend (?:the|this) battle phase|\bcannot attack|\battacking monster"
    r"|\btakes? no [^.;]{0,20}damage|\bdamage you (?:would )?take\b[^.;]{0,60}(?:halved|\b0\b)|\bdamage to you 0\b|\bnow targets the new target"
    r"|\bplace \d [^.;:]{0,40}from the field on"
    r"|\bmonsters? (?:currently )?(?:on the field )?loses? (?:\d+ )?atk\b|\bmake the atk of 1 monster on the field 0\b"
    r"|\b(?:destroy|banish|return|shuffle|change|take control of) " + OTHERS + r"(?:up to )?(?:\d|all|any|as many|that|those)\b"
    r"|\btarget " + OTHERS + r"[^.;:]{0,60} (?:on the field|your opponent controls)[^.;:]{0,20}; "
    r"(?:destroy|banish|return|send|change|negate|take control|it cannot)|\bchange the attack target")
THEIRS = re.compile(r"\bopponent|\beither (?:player's )?(?:gy|graveyard)")
PROTECTS = re.compile(r"\bcannot be destroyed|\bprevent [^.;]{0,60} from being destroyed")
STRONGER = re.compile(r"\bgains?\b(?! lp)[^.;]{0,60}\b(?:atk|def)\b|\b(?:atk|def)\b[^.;]{0,40}\bbecomes?\b")
# Damage to the opponent stops nothing, and neither does what is said about the card that was just summoned.
NO_ANSWER = re.compile(r"inflict [^.;]{0,60}damage to your opponent(?: equal to [^.;,]*)?|(?:but|and) (?:negate its effects|its effects are negated)"
                       r"|\bcannot attack directly|\bif (?:only |you destroyed an |your )*opponent[^,;]*,"
                       r"|your opponent cannot (?:activate|respond)[^.;]* in response[^.;]*")
OWN_TARGET = re.compile(r"\btarget (?:1|that|up to)[^.;]{0,60}\byou control\b|\btarget 1 [^.;]{0,60}\bin your (?:gy|graveyard)\b")
FOLLOWS = re.compile(r"(?:if|when) (?:it is |you do|this card is )?(?:special )?summoned this way|this is a quick effect|the equipped monster")
CHOICE = re.compile(r"\b(?:these|this|the appropriate|the following) effects?\b")
FLOODGATE = re.compile(r"your opponent cannot (?!target|attack|activate)|neither player can")
STANDING = re.compile(r"if this card is (?:normal or )?special summoned(?: from the hand)?: ")


def is_hand_trap(card: Optional[Any]) -> bool:
    """``card``: an ``ApiCard``. Read once per text and then kept, so a changed text is read again."""
    if card is None:
        return False
    known = EXCEPTIONS.get(card.id)
    return known[0] if known else by_text(card.type or "", card.desc or "")


@lru_cache(maxsize=32768)
def by_text(kind: str, text: str) -> bool:
    kind = kind.lower()
    if any(word in kind for word in NEVER):
        return False
    text = re.sub(r"\s+", " ", text.lower().replace("’", "'"))
    if "monster" in kind:
        return _monster(text.split("[ monster effect ]")[-1])
    if "trap" in kind or "spell" in kind:
        return _from_hand_trap(text, is_spell="spell" in kind)
    return False


def _sentences(text: str) -> List[str]:
    return [part for part in (part.strip() for part in re.split(r"(?<=\.)\s+|(?=●)", text)) if part]


def _parts(sentence: str) -> Tuple[str, str]:
    """When it can be used, and what it does."""
    for sign in (":", "you can"):
        before, found, after = sentence.partition(sign)
        if found:
            return before, after
    return "", sentence


def _with_what_follows(sentences: List[str], start: int) -> str:
    """The effect that starts there, with its choices and with what holds for a card summoned by it."""
    found = [sentences[start]]
    for following in sentences[start + 1:]:
        if following.startswith("●") and not found[0].startswith("●") and CHOICE.search(" ".join(found)) or FOLLOWS.match(following):
            found.append(following)
        elif not following.startswith(("you can only", "you must control")):
            break
    return " ".join(found)


def _in_their_turn(when: str, effect: str) -> bool:
    return not OWN_TURN.search(when) and bool(QUICK.search(when) or "this is a quick effect" in effect or EVENT.search(when) and ("opponent" in when or not OWN_SIDE.search(when)))


def _answers(when: str, effect: str) -> bool:
    effect = NO_ANSWER.sub("", effect)
    if OWN_TARGET.search(effect) and "opponent" not in effect:
        effect = re.sub(r"\b(?:that|those) (?:target|monster)s?", "it", effect)
    if STOPS.search(effect) or THEIRS.search(effect):
        return True
    return "summon this card" not in effect and bool(PROTECTS.search(effect) or BATTLE.search(when) and STRONGER.search(effect))


def _monster(text: str) -> bool:
    sentences = _sentences(text)
    for number, sentence in enumerate(sentences):
        if not FROM_HAND.search(sentence):
            continue
        when, effect = _parts(_with_what_follows(sentences, number))
        if not _in_their_turn(when, effect):
            continue
        if _answers(when, effect):
            return True
        if "summon this card" in effect and ("opponent" in when or QUICK.search(when)) and any(
                STANDING.match(other) and STOPS.search(NO_ANSWER.sub("", other)) or FLOODGATE.match(other) for other in sentences):
            return True  # it comes to the field only to stop something there
    return False


def _from_hand_trap(text: str, *, is_spell: bool) -> bool:
    sentences = _sentences(text)
    allowing = [one for one in sentences if FROM_HAND_TRAP.search(one)]
    if not allowing or is_spell and not any(QUICK.search(one) for one in allowing) or all(OWN_TURN.search(one) for one in allowing):
        return False
    return any(_answers(*_parts(one)) for one in sentences if one not in allowing and not one.startswith("if you activated this card"))
