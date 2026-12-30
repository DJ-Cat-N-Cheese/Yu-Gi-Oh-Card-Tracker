"""An assistant names printings by code and rarity: after a correction that means what the pages show (#687)."""

from tests.test_mcp_server import _calls, _data, app_env, run  # noqa: F401 (fixtures)
from tests.test_printing_names_crossing import RARITY, A, B, World


def test_crossed_codes_over_mcp(app_env, tmp_path, monkeypatch):  # noqa: F811
    world = World(app_env, tmp_path / "db", monkeypatch)
    world.correct(a="ALP-EN002", b="ALP-EN001")
    world.own((A, "ALP-EN001", 2), (B, "ALP-EN002", 3))
    entry = {"card_id": 1, "set_code": "ALP-EN002", "rarity": RARITY}
    calls = (("collection_move_entry", {"collection": "main.json", "entry": entry, "to_storage": "Binder A", "quantity": 1}),
             ("collection_edit_entry", {"collection": "main.json", "entry": entry, "changes": {"condition": "Played"}}),
             ("collection_add_card", {"collection": "main.json", "card_id": 1, "set_code": "ALP-EN002", "rarity": RARITY, "quantity": 1}),
             ("collection_remove_card", {"collection": "main.json", "card_id": 1, "set_code": "ALP-EN002", "rarity": RARITY}))
    expected = ({"A": 2, "B": 3}, {"A": 2, "B": 3}, {"A": 3, "B": 3}, {"B": 3})
    for call, held in zip(calls, expected):
        for result in run(_calls(app_env.api("write"), call)):
            _data(result)
        assert world.held() == held, call[0]
