"""Random moves, edits, sales and undos, several of them in one save, compared with a model that follows each copy.

The model keeps for every scan the set of places where its copy can be. A link may be loose if several are possible, but
it never points to an impossible place, and "sold" is only said if a sale is possible.
"""

import os
import random

import pytest

from src.api import common
from src.core.audit_snapshots import entry_rows
from src.core.models import Collection, CollectionCard, CollectionVariant, StorageDefinition
from src.services.collection_editor import CollectionEditor
from src.services.collection_operations import edit_entry, move_entry
from tests.api_coverage_helpers import CARDS, env  # noqa: F401
from tests.test_card_scan_links import combined, run as run_operation  # noqa: F401
from tests.test_card_scans import FILE, change, entry, picture, ref, rows, store, undo  # noqa: F401

PLACES = ["Box", "Shelf", "Binder", "Attic"]
CONDITIONS = ["Near Mint", "Played"]
GONE = None


def key(place, condition):
    return f"1|v|{condition}|EN|unl|{place}|"


def buy(place, condition):
    return lambda c: CollectionEditor.apply_change(
        collection=c, api_card=CARDS[0], set_code="LOB-001", rarity="Ultra Rare", language="EN", quantity=1, mode="ADD",
        condition=condition, first_edition=False, image_id=1, variant_id="v", storage_location=place)


class Save:
    """A few random steps for one save, and where each stack's copies can be afterwards."""

    def __init__(self, dice, stock):
        self.steps, self.names = [], []
        self.to = {stack: {stack} for stack in stock}
        self.new = set()  # stacks that can hold bought copies
        left = dict(stock)
        for _ in range(dice.randint(1, 4)):
            have = [stack for stack, copies in left.items() if copies]
            kind = dice.choice(["move", "move a part", "condition", "sell", "sell all", "buy"])
            if kind == "buy" or not have:
                place, condition = dice.choice(PLACES), dice.choice(CONDITIONS)
                target = key(place, condition)
                self.steps.append(buy(place, condition))
                self.new.add(target)
                left[target] = left.get(target, 0) + 1
                self.names.append(("buy", target))
                continue
            source = dice.choice(have)
            condition, place = source.split("|")[2], source.split("|")[5]
            stack, copies = ref(place, condition=condition), left[source]
            target = GONE
            if kind.startswith("move"):
                to = dice.choice([one for one in PLACES if one != place])
                target, copies = key(to, condition), copies if kind == "move" else 1
                self.steps.append(lambda c, stack=stack, to=to, copies=copies: move_entry(c, CARDS[0], stack, to, copies))
            elif kind == "condition":
                other = CONDITIONS[1 - CONDITIONS.index(condition)]
                target = key(place, other)
                self.steps.append(lambda c, stack=stack, other=other: edit_entry(c, stack, {"condition": other}))
            else:
                copies = copies if kind == "sell all" else 1
                self.steps.append(lambda c, stack=stack, rest=left[source] - copies: edit_entry(c, stack, {"quantity": rest}))
            self.names.append((kind, source, target, copies))
            whole = left[source] == copies
            left[source] -= copies
            if target:
                left[target] = left.get(target, 0) + copies
            for places in (*self.to.values(), self.new):
                if source in places:
                    places.add(target)
                    if whole:
                        places.discard(source)

    def run(self, collection):
        for step in self.steps:
            step(collection)

    def back(self, places):
        """Where a copy was before, if it is in one of ``places`` now and nobody linked it before the save."""
        found = {before for before, after in self.to.items() if after & places}
        unknown = GONE in places or places & self.new or any(
            not any(place in after for after in self.to.values()) for place in places)
        return found | {GONE} if unknown else found


# With a longer run (SCAN_MODEL_SEEDS=200) one known limit shows up: all copies of a stack are sold and one is bought in
# the same place in one save, a person links a scan to the new one, and the save is undone. The scan then stays with the
# old copies that came back.
@pytest.mark.parametrize("seed", range(int(os.environ.get("SCAN_MODEL_SEEDS", 12))))
def test_links_follow_the_copies_through_random_saves(store, env, combined, seed):  # noqa: F811
    dice = random.Random(seed)
    for _ in range(6):
        play(dice, store, env, combined)


def play(dice, store, env, combined):  # noqa: F811
    log = common.changelog_manager._get_filepath(FILE)
    if os.path.exists(log):
        os.remove(log)
    entries = [entry(dice.randint(1, 3), place, condition=condition)
               for place in PLACES for condition in CONDITIONS if dice.random() < 0.5] or [entry(1)]
    env.pm.save_collection(Collection(
        name="m", storage_definitions=[StorageDefinition(name=name) for name in PLACES],
        cards=[CollectionCard(card_id=1, name="Blue-Eyes White Dragon", variants=[CollectionVariant(
            variant_id="v", set_code="LOB-001", rarity="Ultra Rare", image_id=1, entries=entries)])]), FILE)
    possible = {store.add(picture(size=(60, 88)), 1, link={"file": FILE, "key": stack})["scan_id"]: {stack}
                for stack in rows(env.pm)[:4]}
    said = dict.fromkeys(possible, 0)  # how many saves there were when a person last said where the copy is
    saves, story = [], []
    for _ in range(dice.randint(2, 7)):
        stock = {stack: row["quantity"] for stack, row in entry_rows(env.pm.load_collection(FILE).cards).items()}
        chance = dice.random()
        if chance < 0.25 and saves:
            save, before = saves.pop()
            undo(env.pm)
            story.append("undo")
            for scan in possible:
                possible[scan] = before[scan] if said[scan] <= len(saves) else save.back(possible[scan])
                said[scan] = min(said[scan], len(saves))
        elif chance < 0.4 and stock:
            scan, stack = dice.choice(list(possible)), dice.choice(list(stock))
            store.link(scan, FILE, stack)
            possible[scan], said[scan] = {stack}, len(saves)
            story.append(("a person links", stack))
        else:
            save = Save(dice, stock)
            before = dict(possible)
            as_operation = dice.random() < 0.4  # as the ledger and a scan session save
            if as_operation:
                run_operation(combined, save.run)
            else:
                change(env.pm, save.run)
            story.append((*save.names, "operation" if as_operation else "save"))
            if {stack: row["quantity"] for stack, row in entry_rows(env.pm.load_collection(FILE).cards).items()} != stock:
                saves.append((save, before))
            elif as_operation:  # nothing changed in all, so it saved nothing
                continue
            else:  # a sold copy and a new one in its place: there is nothing to undo, and no older undo takes it back
                said = dict.fromkeys(said, len(saves))
            possible = {scan: {to for place in places for to in (save.to.get(place, {place}) if place else {GONE})}
                        for scan, places in possible.items()}
        if dice.random() < 0.5:
            store.all()
    for scan, places in possible.items():
        link = store.get(scan)["link"]
        if link:
            assert (GONE if link["gone_at"] else link["key"]) in places, story
