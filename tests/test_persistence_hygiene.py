import json
import logging
import os
from unittest.mock import patch

import pytest

from src.core.changelog_manager import ChangelogManager
from src.core.config import ConfigManager
from src.core.models import Collection, Deck
from src.core.persistence import PersistenceManager


def test_save_collection_unsupported_extension_rejects_without_leaking_temp_files(tmp_path):
    collections_dir = tmp_path / "collections"
    manager = PersistenceManager(
        data_dir=str(collections_dir),
        decks_dir=str(tmp_path / "decks"),
    )

    with pytest.raises(ValueError, match="Unsupported file format"):
        manager.save_collection(Collection(name="Bad"), "collection.txt")

    assert list(collections_dir.iterdir()) == []


def test_save_ui_state_preserves_existing_file_and_cleans_temp_on_serialization_error(tmp_path, monkeypatch):
    monkeypatch.setattr("src.core.persistence.DATA_DIR", str(tmp_path))
    manager = PersistenceManager(
        data_dir=str(tmp_path / "collections"),
        decks_dir=str(tmp_path / "decks"),
    )

    manager.save_ui_state({"selected": "main.json"})
    assert manager.load_ui_state() == {"selected": "main.json"}

    # Unserializable payload must NOT truncate existing ui_state.json or leave .tmp files
    manager.save_ui_state({"broken": object()})

    assert manager.load_ui_state() == {"selected": "main.json"}
    assert [p.name for p in tmp_path.iterdir() if p.name.endswith(".tmp")] == []


def test_save_deck_preserves_existing_file_and_cleans_temp_on_replace_failure(tmp_path):
    decks_dir = tmp_path / "decks"
    manager = PersistenceManager(
        data_dir=str(tmp_path / "collections"),
        decks_dir=str(decks_dir),
    )

    manager.save_deck(Deck(name="BlueEyes", main=[89631139]), "BlueEyes.ydk")
    original_content = (decks_dir / "BlueEyes.ydk").read_text(encoding="utf-8")

    with patch("src.core.persistence.os.replace", side_effect=OSError("disk full")):
        with pytest.raises(OSError, match="disk full"):
            manager.save_deck(Deck(name="BlueEyes", main=[46986414]), "BlueEyes.ydk")

    assert (decks_dir / "BlueEyes.ydk").read_text(encoding="utf-8") == original_content
    assert [p.name for p in decks_dir.iterdir() if p.name.endswith(".tmp")] == []


def test_save_deck_content_preserves_existing_file_and_cleans_temp_on_failure(tmp_path):
    decks_dir = tmp_path / "decks"
    manager = PersistenceManager(
        data_dir=str(tmp_path / "collections"),
        decks_dir=str(decks_dir),
    )

    manager.save_deck_content("#main\n111\n", "Import.ydk")

    with patch("src.core.persistence.os.replace", side_effect=OSError("write failed")):
        with pytest.raises(OSError, match="write failed"):
            manager.save_deck_content("#main\n222\n", "Import.ydk")

    assert (decks_dir / "Import.ydk").read_text(encoding="utf-8") == "#main\n111\n"
    assert [p.name for p in decks_dir.iterdir() if p.name.endswith(".tmp")] == []


def test_config_manager_logs_warning_on_corrupt_config_file(tmp_path, caplog):
    config_path = tmp_path / "config.json"
    config_path.write_text("{not-valid-json", encoding="utf-8")

    with caplog.at_level(logging.WARNING, logger="src.core.config"):
        manager = ConfigManager(str(config_path))

    assert manager.get_language() == "en"
    assert any("Failed to load config file" in rec.message for rec in caplog.records)


def test_changelog_skips_malformed_line_and_atomic_undo_cleans_temp_on_failure(tmp_path, caplog):
    manager = ChangelogManager(str(tmp_path))
    manager.log_change("cards.json", "ADD", {"card_id": 1}, 1)

    log_path = tmp_path / "cards.json.log"
    with open(log_path, "a", encoding="utf-8") as f:
        f.write("{corrupted-json-line\n")

    manager.log_change("cards.json", "REMOVE", {"card_id": 2}, 1)

    with caplog.at_level(logging.WARNING, logger="src.core.changelog_manager"):
        history = manager.load_history("cards.json")

    assert len(history) == 2
    assert [entry["action"] for entry in history] == ["ADD", "REMOVE"]
    assert any("Skipping malformed changelog entry" in rec.message for rec in caplog.records)

    # A failed undo append must leave the file untouched (undo is append-only)
    before_undo = log_path.read_text(encoding="utf-8")
    with patch("src.core.changelog_manager.open", side_effect=OSError("io failure"), create=True):
        assert manager.undo_last_change("cards.json") is None

    assert log_path.read_text(encoding="utf-8") == before_undo
    assert [p.name for p in tmp_path.iterdir() if p.name.endswith(".tmp")] == []

    # Normal undo succeeds and leaves valid remaining entry
    undone = manager.undo_last_change("cards.json")
    assert undone is not None
    assert undone["action"] == "REMOVE"
    remaining = manager.load_history("cards.json")
    assert len(remaining) == 1
    assert remaining[0]["action"] == "ADD"
    # The undone entry stays in the file, followed by an undo marker
    raw_lines = [line for line in log_path.read_text(encoding="utf-8").splitlines() if line.startswith('{"')]
    assert [json.loads(line)["action"] for line in raw_lines] == ["ADD", "REMOVE", "UNDO"]


def test_a_collection_file_looks_like_json_dump_wrote_it(tmp_path):
    from src.core.models import Collection, CollectionCard, CollectionEntry, CollectionVariant

    entries = [CollectionEntry(condition="Near Mint", language="DE", first_edition=True, quantity=2, purchase_price=price, storage_location="Büchse \"☃\"\n")
               for price in (None, 0.1, 12.0, 1234.56)]
    collection = Collection(name="Müller", cards=[CollectionCard(card_id=1, name="Rächer", variants=[
        CollectionVariant(variant_id="a", set_code="LOB-DE001", rarity="Ultra Rare", image_id=None, entries=entries)])])
    PersistenceManager(data_dir=str(tmp_path), decks_dir=str(tmp_path / "decks")).save_collection(collection, "main.json")
    assert (tmp_path / "main.json").read_bytes() == json.dumps(collection.model_dump(mode="json"), indent=2).encode("ascii")
