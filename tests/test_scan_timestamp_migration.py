"""R1-06: scanner timestamps move from purchase_date to scanned_at once, audited."""

from src.core.audit import audit
from src.core.models import Collection, CollectionCard, CollectionEntry, CollectionVariant
from src.core.persistence import PersistenceManager
from src.services.scan_timestamp_migration import migrate_all


def test_only_scanner_timestamps_move_and_rerun_is_a_no_op(tmp_path):
    audit.set_directory(str(tmp_path / "audit"))
    try:
        (tmp_path / "c").mkdir()
        pm = PersistenceManager(data_dir=str(tmp_path / "c"), decks_dir=str(tmp_path / "d"))
        entries = [
            CollectionEntry(quantity=1, purchase_date="2026-03-04T10:11:12.123456"),  # Scan page
            CollectionEntry(quantity=1, condition="Excellent", purchase_date="2026-03-04"),  # a real date
            CollectionEntry(quantity=1, condition="Good", purchase_date="2026-03-04T10:00:00Z"),  # doubtful
        ]
        col = Collection(name="Main", cards=[CollectionCard(card_id=1, name="X", variants=[
            CollectionVariant(variant_id="v", set_code="LOB-001", rarity="Common", entries=entries)])])
        pm.save_collection(col, "main.json")

        report = migrate_all(pm)
        assert report["main.json"]["moved"] == 1
        assert report["main.json"]["left"] == ["1/v: 2026-03-04T10:00:00Z"]
        after = pm.load_collection("main.json").cards[0].variants[0].entries
        assert [(e.purchase_date, e.scanned_at) for e in after] == [
            (None, "2026-03-04T10:11:12.123456"), ("2026-03-04", None), ("2026-03-04T10:00:00Z", None)]
        assert any(e.get("operation") == "Move scanner timestamps from purchase date to scan time"
                   for e in audit.iter_entries())

        again = migrate_all(pm)
        assert again["main.json"]["moved"] == 0
    finally:
        audit.set_directory(None)
