"""Collections in files of a temporary folder, for tests of saving, merging and undo."""

from types import SimpleNamespace

import pytest

from src.core.audit import audit
from src.core.changelog_manager import ChangelogManager
from src.core.models import (ApiCard, ApiCardImage, ApiCardSet, Collection, CollectionCard, CollectionEntry,
                             CollectionVariant, StorageDefinition)
from src.core.persistence import PersistenceManager
from src.core.utils import generate_variant_id

CODE = "TST-EN001"
VARIANT = generate_variant_id(1, CODE, "Common", 1)


def api_card(card_id=1, name=None, codes=(CODE,), **fields):
    fields = {"type": "Effect Monster", "frameType": "effect", "desc": "text", **fields}
    return ApiCard(id=card_id, name=name or f"Card {card_id}",
                   card_images=[ApiCardImage(id=card_id, image_url="u", image_url_small="s")],
                   card_sets=[ApiCardSet(set_name="Test Set", set_code=code, set_rarity="Common", image_id=card_id,
                                         variant_id=generate_variant_id(card_id, code, "Common", card_id))
                              for code in codes], **fields)


def owned(card_id, *entries, code=CODE):
    return CollectionCard(card_id=card_id, name=f"Card {card_id}", variants=[CollectionVariant(
        variant_id=generate_variant_id(card_id, code, "Common", card_id), set_code=code, rarity="Common",
        image_id=card_id, entries=[CollectionEntry(**e) for e in entries])])


def make(name, *cards, storages=()):
    return Collection(name=name, cards=list(cards), storage_definitions=[
        StorageDefinition(name=s, type="Box") for s in storages])


def stacks(col):
    return [e for c in col.cards for v in c.variants for e in v.entries]


def copies(col):
    return sum(e.quantity for e in stacks(col))


def known_cost(col):
    from src.core.stack_cost import entry_cost
    return round(sum(entry_cost(e).total for e in stacks(col)), 6)


@pytest.fixture
def env(tmp_path):
    audit.set_directory(str(tmp_path / "audit"))
    folders = {"data_dir": str(tmp_path / "collections"), "decks_dir": str(tmp_path / "decks")}
    yield SimpleNamespace(pm=PersistenceManager(**folders), log=ChangelogManager(str(tmp_path / "changelogs")), tmp=tmp_path,
                          on_disk=lambda name: PersistenceManager(**folders).load_collection(name))
    audit.set_directory(None)
