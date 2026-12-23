"""Completes the items a caller names: game, label and details come from what the app knows, not from the caller.

The ledger compares items by kind, game and key and trusts what it gets. So whatever comes in from outside passes
here first: an item that is written a little differently would count as another card, and its value twice.
"""

from __future__ import annotations

import logging
import re
from typing import Any, Dict, Iterator, Optional

from src.core.models import Collection, CollectionCard, CollectionVariant
from src.services.import_drafts.plan import normal
from src.services.ledger.model import ItemRef, Pull, Transaction, compare_by
from src.services.ledger.service import Draft, LedgerService, TransactionInput
from src.services.printing_ids import printing_ids
from src.services.purchases_service import CONDITIONS
from src.services.sealed.products import SealedProduct
from src.services.sealed.yugioh import GAME, CardInput, check_language

logger = logging.getLogger(__name__)
compare_by(GAME, printing_ids.printing_key)
FACETS = {"card": {"language", "condition", "edition"}, "sealed": {"language"}, "accessory": set()}


class UnknownItem(ValueError):
    pass


def held_as(card: CollectionCard, variant: CollectionVariant) -> ItemRef:
    """A printing as a collection file has it. Language and condition are of its stacks, not of the printing."""
    return CardInput.model_construct(card_id=card.card_id, variant_id=variant.variant_id, name=card.name, language=None, condition=None,
                                     set_code=variant.set_code, rarity=variant.rarity, image_id=variant.image_id, first_edition=None).item()


def only_number(label: str, item: ItemRef) -> bool:
    """Whether a label names a card by its number alone, as entries did that were written without the catalog."""
    card_id = item.key.partition("/")[0]
    return item.kind == "card" and card_id.isascii() and card_id.isdigit() and (not label or label == item.key or label.split()[0] == card_id)


def _name_of(card_id: str) -> Optional[str]:
    from src.services.ygo_api import ygo_service

    card = ygo_service.get_card(int(card_id))
    return card.name if card else None


def shown_label(item: ItemRef) -> str:
    """Its name. A card that was recorded with its number alone gets the name the catalog has for it, if that is loaded."""
    label = item.label.strip()
    name = _name_of(item.key.partition("/")[0]) if only_number(label, item) else None
    return " ".join(part for part in (name, item.info.get("set_code")) if part) if name else label or item.key


def named(item: ItemRef) -> ItemRef:
    """The item as it is shown, see :func:`shown_label`."""
    label = shown_label(item)
    return item if label == item.label else item.model_copy(update={"label": label})


_NUMBER = re.compile(r"(?<=\dx )(\d{1,10})(?:/[\w-]+)?(?=\s|$)|(?<![\w/-])(\d{1,10})/[\w-]+")


def named_text(summary: str) -> str:
    """What a stored summary says, with names in place of card numbers: "Sold 1x 1002/v2-0" becomes "Sold 1x Azure Knight"."""
    return _NUMBER.sub(lambda found: _name_of(found[1] or found[2]) or found[0], summary)


def complete(data: TransactionInput, draft: Draft) -> TransactionInput:
    """The same entry with complete items. Raises :class:`UnknownItem` for one that does not exist."""
    known, lines = _Known(draft), []
    for line in data.lines:
        if line.item is not None:
            item = known.item(line.item)
            line = line.model_copy(update={"item": item, "label": "" if only_number(line.label.strip(), item) else line.label})
        lines.append(line)
    return data.model_copy(update={"lines": lines})


def complete_item(item: ItemRef, draft: Draft) -> ItemRef:
    return _Known(draft).item(item)


def known_item(item: ItemRef, ledger: LedgerService, collection: Optional[Collection] = None) -> ItemRef:
    """An item of which only the id is given, with what an entry or a collection says about that id. The catalog has no
    German printings, for example, and then the id alone does not say which printing it is."""
    if item.kind != "card" or "/" not in item.key or item.info or printing_ids.printing_key(item) != item.key:
        return item
    held = next((held_as(card, variant) for card in (collection.cards if collection else ()) for variant in card.variants
                 if f"{card.card_id}/{variant.variant_id}" == item.key), None) or ledger.described(item.kind, item.key)
    info = held.info if held else _Known(Draft(ledger))._in_collections().get(item.key)
    return item.model_copy(update={"info": info}) if info else item


class _Known:
    def __init__(self, draft: Draft) -> None:
        self.draft = draft
        self._ledger: Optional[Dict[Any, ItemRef]] = None
        self._collections: Optional[Dict[str, Dict[str, Any]]] = None

    def item(self, given: ItemRef) -> ItemRef:
        name = f"{given.kind} {given.key}"
        if given.kind not in FACETS:
            raise UnknownItem(f"{name}: kind must be card, sealed or accessory; anything else is an expense without an item")
        if given.game != GAME:
            raise UnknownItem(f"{name}: game must be {GAME} or left out")
        extra = set(given.facets) - FACETS[given.kind]
        if extra:
            raise UnknownItem(f"{name}: unknown facets: {', '.join(sorted(extra))}")
        return {"card": self._card, "sealed": self._sealed, "accessory": self._accessory}[given.kind](given)

    def _accessory(self, given: ItemRef) -> ItemRef:
        """Sleeves, boxes, comics: known by name only, written like the import writes them."""
        earlier = self._in_ledger(given)
        if earlier is not None:
            return earlier.model_copy(update={"label": given.label or earlier.label})
        name = given.label or given.key
        return ItemRef(kind="accessory", game=GAME, key=normal(name)[:200] or "accessory", label=name)

    def _sealed(self, given: ItemRef) -> ItemRef:
        language = check_language(given.facets.get("language"))
        product = self.draft.all("product", SealedProduct).get(given.key)
        if product is not None:
            return product.item(language)
        earlier = self._in_ledger(given)  # from before this was checked
        if earlier is None:
            raise UnknownItem(f"there is no sealed product {given.key}; create it first or look its id up")
        return earlier.model_copy(update={"game": GAME, "facets": {"language": language} if language else {}})

    def _card(self, given: ItemRef) -> ItemRef:
        card_id, _, variant_id = given.key.partition("/")
        earlier = self._in_ledger(given)
        if not variant_id and earlier is not None:  # an old order that does not say which printing it was
            return given.model_copy(update={"label": shown_label(earlier), "info": earlier.info})
        if not (card_id.isascii() and card_id.isdigit()) or not variant_id:
            raise UnknownItem(f"{given.key!r} is no card; the key is <card_id>/<variant_id>")
        condition, edition = given.facets.get("condition"), given.facets.get("edition")
        if condition is not None and condition not in CONDITIONS:
            raise UnknownItem(f"{given.key}: condition must be one of {', '.join(CONDITIONS)}")
        if edition is not None and edition not in ("1st", "unlimited"):
            raise UnknownItem(f"{given.key}: edition must be 1st or unlimited")
        key = f"{int(card_id)}/{variant_id}"
        found = self._details(key, given)
        # Only what the caller says: the set code names the language of the printing in the database, not that of this copy.
        named = {"language": check_language(given.facets.get("language")), "condition": condition, "edition": edition}
        facets = {name: value for name, value in named.items() if value}
        if found is None:
            return given.model_copy(update={"game": GAME, "key": key, "facets": facets, "label": shown_label(given)})
        return CardInput(**{"card_id": int(card_id), "variant_id": variant_id, **found}).item().model_copy(update={"facets": facets})

    def _details(self, key: str, given: ItemRef) -> Optional[Dict[str, Any]]:
        """Name, set code, rarity and picture of a printing, and its id if the caller named another. ``None``: cannot be
        looked up right now."""
        card_id, _, variant_id = key.partition("/")
        from src.services.ygo_api import ygo_service

        card = ygo_service.get_card(int(card_id))
        for one in (card.card_sets or []) if card else []:
            if one.variant_id == variant_id:
                return {"name": card.name, "set_code": one.set_code, "rarity": one.set_rarity or "", "image_id": one.image_id}
        found = self._in_collections().get(key)
        if found is not None:
            return found
        earlier = self._in_ledger(given.model_copy(update={"key": key}))
        if earlier is None and given.info.get("set_code"):
            same = self._described(int(card_id), given.info)
            if len(same) > 1:
                raise UnknownItem(f"nobody knows the printing {key}, and several fit its description: {', '.join(sorted(same))}; name one of them")
            if same:
                [(known, details)] = same.items()
                return {**details, "variant_id": known.partition("/")[2]}
        for ref in (earlier, given):  # a new printing the caller describes is taken as described
            if ref is not None and ref.info.get("set_code"):
                code = str(ref.info["set_code"])
                return {"name": card.name if card else ref.label.removesuffix(f" {code}"), "set_code": code,
                        "rarity": str(ref.info.get("rarity") or ""), "image_id": ref.info.get("image_id")}
        if ygo_service.get_card_index():
            raise UnknownItem(f"nobody knows the printing {key}: it is not in the card database, in a collection or in the ledger; "
                              "look the ids up, or describe it with info: {set_code, rarity}")
        return None

    def _described(self, card_id: int, info: Dict[str, Any]) -> Dict[str, Dict[str, Any]]:
        """The known printings of this card with the set code and, as far as they are given, the rarity and picture."""
        from src.services.ygo_api import ygo_service

        card, known = ygo_service.get_card(card_id), {}
        for item in self._refs():
            if item.kind == "card" and "/" in item.key and item.info.get("set_code"):
                code = str(item.info["set_code"])
                known[item.key] = {"name": item.label.removesuffix(f" {code}"), "set_code": code, "rarity": str(item.info.get("rarity") or ""),
                                   "image_id": item.info.get("image_id")}
        known.update(self._in_collections())
        known.update({f"{card_id}/{one.variant_id}": {"name": card.name, "set_code": one.set_code, "rarity": one.set_rarity or "", "image_id": one.image_id}
                      for one in (card.card_sets or [] if card else []) if one.variant_id})
        wanted = {name: str(info[name]).strip().lower() for name in ("set_code", "rarity") if info.get(name)}
        same = {key: one for key, one in known.items() if key.startswith(f"{card_id}/")
                and all(str(one[name]).strip().lower() == value for name, value in wanted.items())}
        pictured = {key: one for key, one in same.items() if info.get("image_id") is not None and one["image_id"] == info["image_id"]}
        return pictured or same

    def _in_ledger(self, given: ItemRef) -> Optional[ItemRef]:
        if self._ledger is None:
            self._ledger = {(i.kind, i.key): i for i in self._refs()}
        return self._ledger.get((given.kind, given.key))

    def _refs(self) -> Iterator[ItemRef]:
        for tx in self.draft.all("tx", Transaction).values():
            yield from (line.item for line in tx.lines if line.item)
        yield from (pull.item for pull in self.draft.all("pull", Pull).values())

    def _in_collections(self) -> Dict[str, Dict[str, Any]]:
        if self._collections is None:
            from src.services import operations

            store, self._collections = operations.operations.store, {}
            for name in store.list_collections():
                try:
                    cards = store.load_collection(name).cards
                except Exception as exc:  # one damaged file must not stop the entry
                    logger.warning("Items: %s cannot be read: %s", name, exc)
                    continue
                for card in cards:
                    for v in card.variants:
                        self._collections[f"{card.card_id}/{v.variant_id}"] = {
                            "name": card.name, "set_code": v.set_code, "rarity": v.rarity or "", "image_id": v.image_id}
        return self._collections
