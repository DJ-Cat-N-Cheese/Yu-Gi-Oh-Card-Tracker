"""History page rendering (#588)."""
from unittest.mock import MagicMock, patch

from src.ui import history


def _entry(**extra):
    return {"id": "e1", "timestamp": "2026-12-18T10:00:00.000Z", "action": "update", "entity_type": "deck",
            "entity_id": "main/a.ydk", "source": "ui", "actor": {"kind": "user", "name": "owner"},
            "before": {"main": [1]}, "after": {"main": [1, 2]}, "correlation_id": "c1", **extra}


def test_entry_details_are_built_only_when_the_entry_is_opened():
    """Highlighted before/after JSON is hundreds of DOM nodes per entry; build it lazily."""
    fake_ui = MagicMock()
    body = MagicMock()
    body.default_slot.children = []
    fake_ui.column.return_value.classes.return_value = body
    with patch.object(history, "ui", fake_ui):
        history.render_entry(_entry(), on_related=lambda cid: None)
        fake_ui.code.assert_not_called()

        expansion = fake_ui.expansion.return_value.classes.return_value.props.return_value
        on_change = expansion.__enter__.return_value.on_value_change.call_args.args[0]
        on_change(MagicMock(value=False))  # closing does nothing
        fake_ui.code.assert_not_called()
        on_change(MagicMock(value=True))
        assert fake_ui.code.call_count == 3  # details, before, after

        body.default_slot.children = ["already built"]
        on_change(MagicMock(value=True))  # reopening does not build twice
        assert fake_ui.code.call_count == 3


def test_entry_with_a_blob_links_to_the_full_change():
    fake_ui = MagicMock()
    body = MagicMock()
    body.default_slot.children = []
    with patch.object(history, "ui", fake_ui):
        history.fill_entry_details(_entry(metadata={"blob": {"path": "blobs/e1.json.gz"}}), body, lambda cid: None)
    fake_ui.link.assert_called_once()
    assert fake_ui.link.call_args.args[1] == "/api/v1/history/e1/full"
