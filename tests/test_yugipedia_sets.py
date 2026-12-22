"""Set lists and release dates from Yugipedia pages (made-up examples in the real page format)."""

import asyncio
import json
from urllib.parse import parse_qs

import pytest

from src.services import yugipedia_sets as ys
from src.services.sources import SourceClient, SourceError, SourceStore
from tests.test_sources import ok, settings

EN = """{{Set page header}}

== Main pool ==
{{Set list|region=EN|rarities=SR, UR|print=Reprint|
AAA-EN001; First Dragon
AAA-EN001; First Dragon // description::(alternate art)
AAA-EN002; Second Mage (card); QCScR; New
AAA-EN003; Third Imp; Ultra Rare, Shiny Rare //description::(four unique artworks)
<!-- AAA-EN004; Hidden; C -->
AAA-EN???; Fifth Thing;
AAA-EN006; {{Ruby|Sixth|x}}; Common
}}

== Extra ==
{{Set list|region=EN|
AAA-ENS01; Seventh Token; C; ; 3
AAA-EN008; Eighth
}}"""


def test_parse_set_list():
    rows = ys.parse_set_list(EN)
    assert [r["code"] for r in rows] == ["AAA-EN001", "AAA-EN001", "AAA-EN002", "AAA-EN003", None, "AAA-EN006",
                                         "AAA-ENS01", "AAA-EN008"]
    assert rows[0]["rarities"] == ["Super Rare", "Ultra Rare"] and rows[1]["other_art"] and not rows[0]["other_art"]
    assert rows[2]["rarities"] == ["Quarter Century Secret Rare"]
    assert rows[3]["rarities"] == ["Ultra Rare"] and rows[3]["unknown"] == ["Shiny Rare"] and rows[3]["arts"] == 4
    assert rows[-1]["rarities"] == []  # no rarity known yet: never guessed


@pytest.mark.parametrize("text", ["", "{{Set list|", "{{Set list|region=EN|\nAAA-EN001", "{{Set list}}", "}}{{", ";;;\n;"])
def test_damaged_pages_give_no_rows(text):
    assert ys.parse_set_list(text) == []


def test_release_dates_per_region():
    dates = ys.parse_release_dates("""{{Infobox set
| na_release_date = March 9, 2018
| eu_release_date = [[March 8]], 2018<ref>x</ref>
| fr/de_release_date = March 2018
| kr_release_date =
| pt_release_date = soon
| sp_release_date = 2018
}}""")
    assert dates == {"NA": "2018-03-09", "FR": "2018-03-31", "DE": "2018-03-31", "SP": "2018-12-31"} or \
        dates["EU"] == "2018-12-31"
    assert ys.release_date(dates, "DE") == "2018-03-31" and ys.release_date(dates, "NA") == "2018-03-09"
    assert ys.release_date(dates, "IT") is None and ys.release_date({}, "EN") is None


class Wiki:
    """A small stand-in for the API: listing, contents, redirects, continuation."""

    def __init__(self, pages, sets):
        self.pages, self.sets, self.calls, self.fail_at = pages, sets, [], None

    async def __call__(self, url, params, headers):
        self.calls.append(params)
        if self.fail_at == len(self.calls):
            raise OSError("down")
        if params.get("generator") == "allpages":
            names = sorted(self.pages)
            start = names.index(params["gapcontinue"]) if "gapcontinue" in params else 0
            body = {"query": {"pages": [{"title": t, "lastrevid": self.pages[t][0]} for t in names[start:start + 2]]}}
            if start + 2 < len(names):
                body["continue"] = {"gapcontinue": names[start + 2], "continue": "-||"}
            return ok(body)
        source = {**self.pages, **{k: (1, v) for k, v in self.sets.items()}}
        found = [{"title": t, "revisions": [{"revid": source[t][0], "slots": {"main": {"content": source[t][1]}}}]}
                 if t in source else {"title": t, "missing": True} for t in params["titles"].split("|")]
        return ok({"query": {"pages": found}})


@pytest.fixture
def wiki(tmp_path):
    async def sleep(_):
        pass

    web = Wiki({"Set Card Lists:Alpha (TCG-EN)": (10, EN), "Set Card Lists:Alpha (TCG-DE)": (11, EN.replace("-EN", "-DE")),
                "Set Card Lists:Alpha (OCG-JP)": (12, EN)}, {"Alpha": "| na_release_date = March 9, 2018\n| de_release_date = March 8, 2018"})
    client = SourceClient(SourceStore(str(tmp_path)), settings(), web, sleep)
    web.sync = lambda: asyncio.run(ys.YugipediaSets(client, lambda: "2026-12-22").sync())
    web.client = client
    return web


def test_sync_reads_changed_lists_only(wiki):
    first = wiki.sync()
    assert set(first["pages"]) == {"Set Card Lists:Alpha (TCG-EN)", "Set Card Lists:Alpha (TCG-DE)"}
    rows = ys.printings(first)
    assert {(r.code, r.region, r.released) for r in rows} >= {("AAA-EN002", "EN", "2018-03-09"),
                                                                       ("AAA-DE002", "DE", "2018-03-08")}
    before = len(wiki.calls)
    assert wiki.sync()["changed"] == 0 and len(wiki.calls) == before + 2  # the listing only
    wiki.pages["Set Card Lists:Alpha (TCG-DE)"] = (20, "{{Set list|region=DE|\nAAA-DE001; X; C\n}}")
    kept = wiki.sync()["pages"]["Set Card Lists:Alpha (TCG-DE)"]
    assert kept["count"] == 8  # most of the list vanished: keep the old one


def test_an_interrupted_first_fill_goes_on_where_it_stopped(wiki, monkeypatch):
    monkeypatch.setattr(ys, "PAGES_PER_REQUEST", 1)
    monkeypatch.setattr(ys, "SAVE_EVERY", 1)
    wiki.fail_at = 4
    with pytest.raises(SourceError):
        wiki.sync()
    with wiki.client.store.edit_status("yugipedia") as entry:
        entry.pop("not_before")
    wiki.fail_at, before = None, len(wiki.calls)
    done = wiki.sync()
    assert len(done["pages"]) == 2 and sum("Set Card Lists" in c.get("titles", "") for c in wiki.calls[before:]) == 1


def test_a_listing_that_lost_most_pages_is_not_believed(wiki):
    wiki.sync()
    wiki.pages = {k: v for k, v in wiki.pages.items() if "DE" not in k}
    with pytest.raises(SourceError, match="lists only 1"):
        wiki.sync()
