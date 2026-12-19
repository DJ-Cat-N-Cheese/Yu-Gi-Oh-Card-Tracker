"""Reviewed catalog update (#632): Yugipedia source, per-field diff, selective audited apply."""

import asyncio
import json
import os

import pytest

from src.core.audit import audit
from src.core.models import ApiCard
from src.services import catalog_update as cu
from src.services.image_sync import HttpResponse, PoliteFetcher
from tests.test_catalog_overlay import API_V1, _api_card, _h, api, audit_dir, svc  # noqa: F401  (fixtures)

FIXTURE = os.path.join(os.path.dirname(__file__), "fixtures", "yugipedia", "ask_cards.json")


def run(coro):
    return asyncio.run(coro)


def _fixture_results():
    with open(FIXTURE, encoding="utf-8") as handle:
        return json.load(handle)["query"]["results"]


class FakeYugipedia:
    """Answers SMW ``ask`` queries from the saved fixture: ``[[Password::>X]]`` means >= (SMW default)."""

    def __init__(self, page_size=3):
        self.results = _fixture_results()
        self.page_size = page_size
        self.queries = []

    async def get(self, url, params=None, max_bytes=0):
        assert url == cu.YUGIPEDIA_API and params["action"] == "ask" and params["maxlag"] == "5"
        query = params["query"]
        self.queries.append(query)
        assert "[[Medium::TCG]][[Password::+]]" in query and "sort=Password" in query
        cursor = (query.split("[[Password::>")[1].split("]]")[0]) if "[[Password::>" in query else ""
        rows = [(k, v) for k, v in self.results.items() if v["printouts"]["Password"][0] >= cursor]
        body = {"query": {"results": dict(rows[:self.page_size])}}
        return HttpResponse(200, {}, json.dumps(body).encode())


async def _no_sleep(_seconds):
    return None


# --------------------------------------------------------------------------- Yugipedia records


def test_records_from_the_saved_smw_answer():
    records = {r["id"]: r for r in (cu.yugipedia_record(t, v["printouts"]) for t, v in _fixture_results().items())}
    spyral = records[35699]
    assert spyral["names"]["en"] == "SPYRAL Sleeper" and spyral["names"]["de"] == "SPIORAL-Schläfer"
    assert (spyral["attribute"], spyral["level"], spyral["atk"], spyral["def"], spyral["race"]) == (
        "LIGHT", 8, 2800, 1200, "Fiend")
    assert spyral["archetypes"] == ["SPYRAL"] and cu.is_released(spyral)
    link = records[146746]
    assert link["link"] and link["linkval"] == 2 and link["def"] is None and link["level"] is None
    unknown = records[10000]
    assert unknown["atk"] is None and unknown["atk_unknown"] and unknown["def_unknown"]
    assert records[483]["kind"] == "spell" and records[483]["race"] == "Quick-Play"
    assert records[27551]["kind"] == "trap" and records[27551]["race"] == "Continuous"
    assert records[41546]["scale"] == 6
    assert "[[" not in cu.strip_markup(spyral["desc"]) and cu.norm_text("A [[b|B]]!") == cu.norm_text("a b")


def test_fetch_is_batched_resumable_and_polite(tmp_path, monkeypatch):
    monkeypatch.setattr(cu, "PAGE_SIZE", 3)
    fake = FakeYugipedia(page_size=3)
    slept = []

    async def sleep(seconds):
        slept.append(seconds)

    fetcher = PoliteFetcher(fake, sleep=sleep)
    cache = str(tmp_path / "yp.json")
    first = cu.YugipediaCatalog(fetcher, cache)
    assert run(first.fetch(budget=1)) is False and len(first.cards) == 3
    # A new run resumes from the cached cursor instead of starting again.
    second = cu.YugipediaCatalog(fetcher, cache)
    assert run(second.fetch(budget=5)) is True
    assert len(second.cards) == 6 and second.requests == 2  # pages overlap by one (">=" in SMW)
    assert "[[Password::>00027551]]" in fake.queries[1]
    assert slept and all(s <= 1.0 for s in slept)  # Yugipedia: one request per second
    # Complete: a third run makes no request.
    third = cu.YugipediaCatalog(fetcher, cache)
    assert run(third.fetch(budget=5)) is True and third.requests == 0
    assert oct(os.stat(cache).st_mode & 0o777) == "0o644"


def test_maxlag_answer_is_retried_then_used(tmp_path):
    answers = [HttpResponse(200, {"Retry-After": "2"}, b'{"error":{"code":"maxlag","info":"lag"}}')]
    fake = FakeYugipedia(page_size=10)

    class Lagging:
        async def get(self, url, params=None, max_bytes=0):
            return answers.pop(0) if answers else await fake.get(url, params, max_bytes)

    yp = cu.YugipediaCatalog(PoliteFetcher(Lagging(), sleep=_no_sleep), str(tmp_path / "yp.json"))
    assert run(yp.fetch()) is True and len(yp.cards) == 6


# --------------------------------------------------------------------------- the report


def _card(card_id, name, **fields):
    data = {"id": card_id, "name": name, "type": "Effect Monster", "frameType": "effect", "desc": "Text.",
            "race": "Warrior", "attribute": "DARK", "level": 4, "atk": 1000, "def": 1000,
            "card_images": [{"id": card_id, "image_url": "https://example.test/a.jpg",
                             "image_url_small": "https://example.test/s.jpg"}],
            "card_sets": [{"set_name": "Set", "set_code": "AAA-EN001", "set_rarity": "Common"}]}
    data.update(fields)
    return ApiCard(**data)


def _yp(card_id, name, status="Unlimited", **fields):
    record = {"id": card_id, "page": name, "names": {"en": name}, "desc": "Text.", "status": status,
              "archetypes": [], "kind": "monster", "attribute": "DARK", "level": 4, "linkval": None, "atk": 1000,
              "def": 1000, "atk_unknown": False, "def_unknown": False, "scale": None, "race": "Warrior",
              "link": False}
    record.update(fields)
    return record


def _report(current, fresh, yp, overlay=None):
    return cu.build_report({"en": current}, {"en": cu.prepare_cards(fresh)}, {r["id"]: r for r in yp}, overlay)


def _by_id(report):
    return {i["id"]: i for i in report["items"]}


def test_report_prefers_yugipedia_and_flags_what_it_does_not_confirm():
    current = [
        _card(1, "Empire of Endymion"),
        _card(2, "Uria", **{"def": None}),
        _card(3, "Link Guy", level=None, linkval=2, **{"def": None}),
        _card(4, "Old Name"),
        _card(5, "Silver Claw", **{"def": 800}),
        _card(6, "Shade", archetype=None),
    ]
    fresh = [
        _card(1, "Endymion Empire"),                       # YGOPRODeck rename, Yugipedia keeps the name
        _card(2, "Uria", **{"def": 0}),                    # DEF None -> 0, Yugipedia confirms 0
        _card(3, "Link Guy", level=None, linkval=2, **{"def": 0}),   # Link: DEF 0 is not a value
        _card(4, "New Name"),                              # rename both sources agree on
        _card(5, "Silver Claw", **{"def": 800}),           # Yugipedia alone says 700
        _card(6, "Shade", archetype="| supports_archetypes Power Patron"),  # junk archetype
        _card(7, "Brand New", card_sets=[{"set_name": "S", "set_code": "NEW-EN001", "set_rarity": "Rare"}]),
        _card(8, "Leaked", card_sets=[{"set_name": "S", "set_code": "NEW-EN002", "set_rarity": "Rare"}]),
        _card(9, "Not On Wiki"),
    ]
    fresh[4].card_sets.append(fresh[4].card_sets[0].model_copy(update={"set_code": "BBB-EN002"}))
    yp = [_yp(1, "Empire of Endymion"), _yp(2, "Uria", **{"def": 0}),
          _yp(3, "Link Guy", level=None, link=True, linkval=2, **{"def": None}), _yp(4, "New Name"),
          _yp(5, "Silver Claw", **{"def": 700}), _yp(6, "Shade", archetypes=["Power Patron"]), _yp(7, "Brand New"),
          _yp(8, "Leaked", status="Not yet released")]
    report = _report(current, fresh, yp)
    items = _by_id(report)
    assert items["field:en:2:def"]["proposed"] == 0 and items["field:en:2:def"]["selected"]
    assert not any(k.startswith(("field:en:3:", "rename:en:1")) for k in items)
    assert items["rename:en:4:name"]["proposed"] == "New Name" and items["rename:en:4:name"]["selected"]
    claw = items["field:en:5:def"]
    assert claw["proposed"] == 700 and claw["ygoprodeck"] == 800 and not claw["selected"] and claw["review"]
    assert items["new_printing:en:5:BBB-EN002:Common"]["selected"]
    assert items["new_card:en:7"]["printings"] == 1
    assert "new_card:en:8" not in items and "new_card:en:9" not in items
    assert {u["card_id"] for u in report["unreleased_items"]} == {8, 9}
    conflicts = {(c["card_id"], c["field"]) for c in report["conflict_items"]}
    assert conflicts == {(1, "name"), (6, "archetype")}
    assert report["counts"] == {"field:def": 2, "new_card": 1, "new_printing": 1, "rename": 1}
    assert report["preselected"] == 4 and report["review"] == 1
    # #631 hook: with released_only off the leaked card is proposed.
    loose = cu.build_report({"en": current}, {"en": cu.prepare_cards(fresh)}, {r["id"]: r for r in yp}, None,
                            released_only=False)
    assert "new_card:en:8" in _by_id(loose)


def test_local_edits_are_never_proposed_but_listed_when_yugipedia_disagrees():
    current = [_card(1, "My Name", atk=1234)]
    overlay = {"languages": {"en": {"cards": {"1": {"fields": {"name": "My Name", "atk": 1234}}}}}}
    report = _report(current, [_card(1, "Upstream", atk=1500)], [_yp(1, "Upstream", atk=1500)], overlay)
    assert report["items"] == [] and report["local_edit_kept"] == 2
    assert {(c["field"], c["yugipedia"]) for c in report["local_disagree_items"]} == {("name", "Upstream"),
                                                                                      ("atk", 1500)}


def test_selection_by_id_category_and_default():
    report = {"items": [
        {"id": "a", "category": "field", "field": "def", "selected": True},
        {"id": "b", "category": "field", "field": "atk", "selected": False, "review": "x"},
        {"id": "c", "category": "rename", "selected": True},
    ]}
    assert [i["id"] for i in cu.select_items(report)] == ["a", "c"]
    assert [i["id"] for i in cu.select_items(report, categories=["field"])] == ["a"]
    assert [i["id"] for i in cu.select_items(report, categories=["field:atk"], include_flagged=True)] == ["b"]
    assert [i["id"] for i in cu.select_items(report, ids=["b"])] == ["b"]


# --------------------------------------------------------------------------- apply (audited, undoable)


def _seed_cache(cache_dir, fresh_cards, yp_records):
    os.makedirs(cache_dir, exist_ok=True)
    with open(os.path.join(cache_dir, "ygoprodeck_en.json"), "w") as handle:
        json.dump({"data": fresh_cards}, handle)
    with open(os.path.join(cache_dir, "yugipedia_cards.json"), "w") as handle:
        json.dump({"cards": {str(r["id"]): r for r in yp_records}, "cursor": "9", "done": True}, handle)


FRESH = [
    _api_card(1, "Blue-Eyes White Dragon", [("LOB-EN001", "Ultra Rare", "10"), ("SDK-001", "Ultra Rare", "5"),
                                            ("LC01-EN004", "Ultra Rare", "2")]),
    _api_card(2, "Dark Magician Upstream", [("LOB-EN005", "Ultra Rare", "8"), ("SYE-001", "Ultra Rare", "3")]),
    _api_card(3, "Kuriboh", [("MRD-EN071", "Common", "1")]),
    _api_card(4, "Zenet Card", [("ZEN-EN001", "Secret Rare", "1")]),
]
def _yp_name_only(card_id, name):
    return {"id": card_id, "page": name, "names": {"en": name}, "desc": "Original text.", "status": "Unlimited",
            "archetypes": [], "kind": "other"}


YP = [_yp_name_only(1, "Blue-Eyes White Dragon"), _yp_name_only(2, "Dark Magician"),
      _yp_name_only(3, "Kuriboh"), _yp_name_only(4, "Zenet Card")]


def test_apply_is_selective_audited_undoable_and_kept_on_refresh(svc, tmp_path):
    cache = str(tmp_path / "update")
    _seed_cache(cache, FRESH, YP)
    run(svc.update_card_fields(2, {"name": "Dark Magician (mine)"}, "en"))  # a local edit
    job = cu.UpdateJob(cache_dir=cache, service=svc)
    report = run(job.check(languages=["en"], max_requests=0))
    items = _by_id(report)
    assert set(items) == {"rename:en:1:name", "new_printing:en:1:LC01-EN004:Ultra Rare", "new_card:en:4"}
    assert report["local_disagrees"] == 1  # Dark Magician (mine) vs Yugipedia's Dark Magician
    assert run(job.apply(categories=["rename"], dry_run=True))["would_apply"] == 1
    assert svc._cards_cache["en"][0].name == "Blue-Eyes"  # dry run changed nothing

    before = len(audit.query(entity_type="catalog_overlay")["items"])
    result = run(job.apply(categories=["rename", "new_card"]))
    assert (result["fields"], result["cards"], result["printings"]) == (1, 1, 0)
    cards = {c.id: c for c in run(svc.load_card_database("en"))}
    assert cards[1].name == "Blue-Eyes White Dragon" and cards[2].name == "Dark Magician (mine)"
    assert [s.set_code for s in cards[4].card_sets] == ["ZEN-EN001"]
    assert len(audit.query(entity_type="catalog_overlay")["items"]) == before + 1  # one history entry
    left = job.report()
    assert [i["id"] for i in left["items"]] == ["new_printing:en:1:LC01-EN004:Ultra Rare"]

    by_id = run(job.apply(ids=["new_printing:en:1:LC01-EN004:Ultra Rare"]))
    assert by_id["printings"] == 1
    assert run(job.apply(ids=["new_printing:en:1:LC01-EN004:Ultra Rare"]))["selected"] == 0  # gone from report

    # Kept in the overlay: a raw refresh with the old data does not undo the applied items.
    svc.test_refresh()
    cards = {c.id: c for c in run(svc.load_card_database("en"))}
    assert cards[1].name == "Blue-Eyes White Dragon" and 4 in cards
    assert "LC01-EN004" in {s.set_code for s in cards[1].card_sets}
    assert cards[2].name == "Dark Magician (mine)"


def test_incomplete_yugipedia_list_proposes_nothing(svc, tmp_path):
    cache = str(tmp_path / "update")
    _seed_cache(cache, FRESH, YP)
    with open(os.path.join(cache, "yugipedia_cards.json"), "w") as handle:
        json.dump({"cards": {}, "cursor": "", "done": False}, handle)
    report = run(cu.UpdateJob(cache_dir=cache, service=svc).check(languages=["en"], max_requests=0))
    assert report["items"] == [] and report["yugipedia_complete"] is False and report["note"]


# --------------------------------------------------------------------------- API


def test_update_api_check_items_apply(api, tmp_path, monkeypatch):
    cache = str(tmp_path / "update")
    _seed_cache(cache, FRESH, YP)
    monkeypatch.setattr(cu, "update_job", cu.UpdateJob(cache_dir=cache, service=api.svc))
    admin, read = _h(api.keys["admin"]), _h(api.keys["read"])
    c = api.client
    assert c.post("/api/v1/db/update/check", headers=read, json={}).status_code == 403
    checked = c.post("/api/v1/db/update/check", headers=admin,
                     json={"languages": ["en"], "max_requests": 0, "wait": True})
    assert checked.status_code == 200, checked.text
    assert checked.json()["report"]["counts"] == {"new_card": 1, "new_printing": 1, "rename": 1}
    assert "items" not in checked.json()["report"]
    status = c.get("/api/v1/db/update", headers=read).json()
    assert status["report"]["preselected"] == 3
    rows = c.get("/api/v1/db/update/items", headers=read, params={"category": "rename"}).json()
    assert rows["total"] == 1 and rows["items"][0]["proposed"] == "Blue-Eyes White Dragon"
    assert c.post("/api/v1/db/update/apply", headers=read, json={}).status_code == 403
    dry = c.post("/api/v1/db/update/apply", headers=admin, json={}).json()
    assert dry["dry_run"] is True and dry["would_apply"] == 3
    done = c.post("/api/v1/db/update/apply", headers=admin, json={"dry_run": False, "categories": ["new_card"]})
    assert done.json()["cards"] == 1
    assert c.get("/api/v1/db/cards/4", headers=read).status_code == 200
