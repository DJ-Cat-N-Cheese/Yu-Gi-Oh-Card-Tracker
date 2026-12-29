"""Card image sync (#621): sources per printing, politeness, resume, local-only files, image route.

All HTTP is mocked. Card data are real catalog examples (ids, set codes, URLs and
Yugipedia file names as they are in the catalog and on Yugipedia).
"""

import asyncio
import html
import io
import json
import os
import re
from types import SimpleNamespace
from typing import Any, Dict, List, Optional

import pytest
from PIL import Image

from src.core.models import ApiCard, ApiCardImage, ApiCardSet, Collection, CollectionCard, CollectionVariant
from src.services import art_sources, image_sync
from src.services.image_sync import (
    HttpResponse, ImageSync, PoliteFetcher, SourceIndex, SyncOptions, build_plan, pick_yugipedia_file,
    rarity_abbr, validate_image_filename,
)

YGO = "https://images.ygoprodeck.com/images"
API = image_sync.YUGIPEDIA_API


def picture(fmt: str = "JPEG", size=(20, 29), color=(200, 30, 30)) -> bytes:
    out = io.BytesIO()
    Image.new("RGB", size, color).save(out, fmt)
    return out.getvalue()


def ygo_images(*ids: int) -> List[ApiCardImage]:
    return [ApiCardImage(id=i, image_url=f"{YGO}/cards/{i}.jpg", image_url_small=f"{YGO}/cards_small/{i}.jpg")
            for i in ids]


def printing(code: str, rarity: str, image_id: Optional[int], rarity_code: Optional[str] = None) -> ApiCardSet:
    return ApiCardSet(set_name="Set", set_code=code, set_rarity=rarity, set_rarity_code=rarity_code, card_image_id=image_id)


def card(card_id: int, name: str, images: List[ApiCardImage], sets: List[ApiCardSet]) -> ApiCard:
    return ApiCard(id=card_id, name=name, type="Effect Monster", frameType="effect", desc="", card_images=images,
                   card_sets=sets)


# Real examples from the catalog.
DMG = card(38033121, "Dark Magician Girl", ygo_images(38033121, 38033122, 38033123, 38033124, 38033125, 38033126), [
    printing("MVP1-EN056", "Ultra Rare", 38033121, "(UR)"),
    printing("RA03-EN123", "Platinum Secret Rare", 38033123, "(PS)"),
])
DMG_DE = card(38033121, "Dunkles Magier-Mädchen", ygo_images(38033121, 38033122, 38033123, 38033124, 38033125, 38033126), [
    printing("MVP1-DE056", "Ultra Rare", 38033121),
    printing("RA03-DE123", "Platinum Secret Rare", 38033125),
])
BIGFOOT = card(43316238, "Danger! Bigfoot!", ygo_images(43316238), [
    printing("RA03-EN019", "Collector's Rare", 43316238, "(CR)"),
    printing("RA03-EN019", "Collector's Rare", 253582947, "(CR)"),  # app-made id for the alternate artwork
])
BLACK_ROSE = card(73580471, "Black Rose Dragon", ygo_images(73580471), [
    printing("L5DD-ENS02", "Common", 668386086, "(C)"),  # printing-specific id YGOPRODeck has no picture for
])
TELEPORT = card(36494597, "Teleport Fusion", [ApiCardImage(
    id=36494597, image_url="https://ms.yugipedia.com//a/a6/TeleportFusion-DUAD-EN-C-1E.png",
    image_url_small="https://ms.yugipedia.com//thumb/a/a6/TeleportFusion-DUAD-EN-C-1E.png/204px-TeleportFusion-DUAD-EN-C-1E.png",
)], [printing("DUAD-EN060", "Common", 36494597, "(C)")])
DORIADO = card(50208444, "Elemental Saga Doriado", [], [printing("BETB-EN028", "Secret Rare", None, "(ScR)")])

ALLIMAGES: Dict[str, List[Dict[str, str]]] = {
    "DangerBigfoot-RA03-EN-": [
        {"name": "DangerBigfoot-RA03-EN-CR-1E-AA.png", "url": "https://ms.yugipedia.com//1/1a/DangerBigfoot-RA03-EN-CR-1E-AA.png"},
        {"name": "DangerBigfoot-RA03-EN-CR-1E.png", "url": "https://ms.yugipedia.com//2/2b/DangerBigfoot-RA03-EN-CR-1E.png"},
        {"name": "DangerBigfoot-RA03-EN-UR-1E.png", "url": "https://ms.yugipedia.com//3/3c/DangerBigfoot-RA03-EN-UR-1E.png"},
    ],
    "BlackRoseDragon-L5DD-EN-": [
        {"name": "BlackRoseDragon-L5DD-EN-C-1E.png", "url": "https://ms.yugipedia.com//4/4d/BlackRoseDragon-L5DD-EN-C-1E.png"},
        {"name": "BlackRoseDragon-L5DD-EN-ScR-1E.png", "url": "https://ms.yugipedia.com//5/5e/BlackRoseDragon-L5DD-EN-ScR-1E.png"},
    ],
    "ElementalSagaDoriado-BETB-EN-": [
        {"name": "ElementalSagaDoriado-BETB-EN-ScR-1E.png", "url": "https://ms.yugipedia.com//6/6f/ElementalSagaDoriado-BETB-EN-ScR-1E.png"},
    ],
}


FIXTURES = os.path.join(os.path.dirname(__file__), "fixtures", "konami")
KONAMI_IDS = {38033121: 4766, 43316238: 13978, 73580471: 7898, 50208444: 23350, 36494597: 15610,
              46986414: 4041, 89631139: 4007}


ROW_RE = re.compile(r'<div class="t_row\s+pack_iid_(\d+)\s*">(.*?)<!--\s*\.icon\s*-->', re.S)
CARD_NUMBER_RE = re.compile(r'class="card_number">\s*(.*?)\s*</div>', re.S)
PACK_NAME_RE = re.compile(r'class="pack_name[^"]*"\s*>\s*(.*?)\s*</div>', re.S)
DATE_RE = re.compile(r'class="time">\s*(.*?)\s*</div>', re.S)
RARITY_RE = re.compile(r'<div class="lr_icon[^"]*"[^>]*>.*?<span[^>]*>\s*(.*?)\s*</span>', re.S)


def konami_page(rows) -> str:
    """A Konami card page with the same markup as the real one (see the saved excerpt)."""
    parts = []
    for art, code, rarity in rows:
        parts.append(f"""<div class="t_row  pack_iid_{art}">
  <div class="inside"><div class="time">2024-11-07</div>
    <div class="flex_1 contents " ><div class="card_number"> {code} </div>
      <div class="pack_name flex_1" > SOME PACK </div></div>
    <div class="icon rarity"><div class="lr_icon rid_1" style="color:#000"><p>X</p>
      <span style="color:#000"> {rarity} </span></div>
    </div><!-- .icon -->
  </div></div>""")
    return "<html><body>" + "\n".join(parts) + "</body></html>"


def parse_konami_card_page(text: str) -> List[art_sources.KonamiPrint]:
    """The print rows of a Konami card page (``card_search.action?ope=2``)."""
    rows: List[art_sources.KonamiPrint] = []
    for art_id, block in ROW_RE.findall(text or ""):
        number = CARD_NUMBER_RE.search(block)
        rarity = RARITY_RE.search(block)
        pack = PACK_NAME_RE.search(block)
        date = DATE_RE.search(block)
        rows.append(art_sources.KonamiPrint(
            art_id=int(art_id),
            set_code=html.unescape(number.group(1)).strip() if number else "",
            rarity=html.unescape(rarity.group(1)).strip() if rarity else "",
            pack=html.unescape(pack.group(1)).strip() if pack else "",
            date=date.group(1).strip() if date else "",
        ))
    return rows


KONAMI_PAGES = {
    13978: open(os.path.join(FIXTURES, "card_13978_excerpt.html"), encoding="utf-8").read(),
    4041: open(os.path.join(FIXTURES, "card_4041_prints.html"), encoding="utf-8").read(),  # Dark Magician
    4007: open(os.path.join(FIXTURES, "card_4007_prints.html"), encoding="utf-8").read(),  # Blue-Eyes
    7898: konami_page([(1, "LC5D-EN032", "Super Rare")]),  # no L5DD-ENS02 row: falls back to Yugipedia
    23350: konami_page([(1, "BETB-EN028", "Secret Rare"), (1, "BETB-EN028", "Ultra Rare")]),
    4766: konami_page([(1, "MVP1-EN056", "Ultra Rare"), (3, "RA03-EN123", "Platinum Secret Rare"),
                       (4, "RA03-EN123", "Platinum Secret Rare"), (5, "RA03-EN123", "Platinum Secret Rare")]),
}
ART = "https://artworks-en-n.ygoresources.com"
MANIFEST = {"cards": {
    "13978": {"1": {"bestTCG": "//artworks-en-n.ygoresources.com/1/39/78_1.png", "bestArt": "//x"},
              "2": {"bestOCG": "//artworks-jp-n.ygoresources.com/1/39/78_2.png",
                    "bestArt": "//artworks-en-n.ygoresources.com/1/39/78_2.png"}},
    "23350": {"1": {"bestTCG": "//artworks-en-n.ygoresources.com/2/33/50_1.png"}},
    "4766": {"1": {"bestTCG": "//artworks-en-n.ygoresources.com/0/47/66_1.png"}},
    "666": {"1": {"bestTCG": "https://evil.example.com/x.png"}},
    "4041": {str(a): {"bestTCG": f"//artworks-en-n.ygoresources.com/0/40/41_{a}.png"} for a in range(1, 18)},
}}


class FakeHttp:
    """Answers the five hosts like the real services; ``plan`` overrides answers per URL (a list is consumed)."""

    def __init__(self, plan: Optional[Dict[str, Any]] = None):
        self.plan = dict(plan or {})
        self.calls: List[tuple] = []

    async def get(self, url, params=None, max_bytes=None):
        self.calls.append((url, dict(params or {})))
        override = self.plan.get(url)
        if isinstance(override, list) and override:
            return override.pop(0)
        if isinstance(override, HttpResponse):
            return override
        if url == API:
            assert params["maxlag"] == "5" and params["format"] == "json" and params["action"] == "query"
            files = ALLIMAGES.get(params["aiprefix"], [])
            return HttpResponse(200, {}, json.dumps({"query": {"allimages": files}}).encode())
        if url == art_sources.YGOPRODECK_CARDINFO:
            ids = [int(i) for i in params["id"].split(",")]
            if any(i not in KONAMI_IDS for i in ids):
                return HttpResponse(400, {}, b'{"error": "No card matching your query was found"}')
            data = [{"id": i, "misc_info": [{"konami_id": KONAMI_IDS[i]}]} for i in ids]
            return HttpResponse(200, {}, json.dumps({"data": data}).encode())
        if url == art_sources.YGORESOURCES_MANIFEST:
            assert max_bytes and max_bytes > 21 * 1024 * 1024
            return HttpResponse(200, {}, json.dumps(MANIFEST).encode())
        if url.startswith(ART):
            return HttpResponse(200, {}, picture("PNG", size=(256, 372)))
        if "images.ygoprodeck.com" in url:
            # small files are small, large files are large: tells them apart in the tests
            return HttpResponse(200, {}, picture(size=(160, 230) if "cards_small" in url else (600, 870)))
        if "ms.yugipedia.com" in url:
            return HttpResponse(200, {}, picture("PNG", size=(300, 437)))
        return HttpResponse(404, {}, b"not found")

    def hosts(self) -> List[str]:
        return [PoliteFetcher.group(u) for u, _ in self.calls]


def no_sleep_fetcher(client, **kwargs) -> PoliteFetcher:
    slept: List[float] = []

    async def sleep(seconds):
        slept.append(seconds)

    fetcher = PoliteFetcher(client, sleep=sleep, **kwargs)
    fetcher.slept = slept
    return fetcher


@pytest.fixture
def folder(tmp_path):
    images = tmp_path / "images"
    images.mkdir()
    return SimpleNamespace(images=images, index=str(tmp_path / "image_sources.json"), tmp=tmp_path,
                           manifest=str(tmp_path / "cache" / "manifest.json"))


def run_sync(folder, catalog, http, collections=None, stored_rows=True, **options):
    """``stored_rows``: print rows that an earlier version read from Konami are in the index."""
    index = SourceIndex(folder.index)
    if stored_rows:
        index.data.setdefault("konami_cards", {}).update({str(cid): {"fetched_at": "2026-01-01T00:00:00+00:00", "rows": [
            [r.art_id, r.set_code, r.rarity, r.pack, r.date] for r in parse_konami_card_page(page)]}
            for cid, page in KONAMI_PAGES.items()})
    sync = ImageSync(no_sleep_fetcher(http), images_dir=str(folder.images), index=index, manifest_path=folder.manifest)
    report = asyncio.run(sync.run(build_plan(catalog, collections or {}), SyncOptions(**options)))
    return sync, report


def size_of(path) -> tuple:
    with Image.open(path) as img:
        return img.format, img.size


# --------------------------------------------------------------------------- resolving


def test_alternate_artworks_and_language_printings_get_their_own_image_ids():
    plan = build_plan({"en": [DMG], "de": [DMG_DE]})
    for image_id in range(38033121, 38033127):  # every artwork, by its own id
        target = plan.targets[image_id]
        assert target.source() == "ygoprodeck"
        assert target.ygoprodeck == (f"{YGO}/cards_small/{image_id}.jpg", f"{YGO}/cards/{image_id}.jpg")
    by_printing = {(p.language, p.set_code): image_id for p, image_id, _, _ in plan.printing_image}
    assert by_printing[("en", "RA03-EN123")] == 38033123
    assert by_printing[("de", "RA03-DE123")] == 38033125  # the German printing keeps its own artwork
    assert by_printing[("de", "MVP1-DE056")] == 38033121
    assert plan.targets[38033121].card_name == "Dark Magician Girl"  # English name for Yugipedia lookups


def test_dry_run_reports_sources_and_missing_without_downloading(folder):
    http = FakeHttp()
    _, report = run_sync(folder, {"en": [DMG, BIGFOOT, BLACK_ROSE, TELEPORT, DORIADO]}, http, dry_run=True,
                         high_res=True)
    assert report["dry_run"] and report["download"]["downloaded"] == 0
    # 8 catalog artworks; Bigfoot's alternate art and Doriado via Konami + YGOResources;
    # Teleport Fusion's catalog URL and Black Rose's L5DD printing via Yugipedia.
    assert report["images"]["by_source"] == {"ygoprodeck": 8, "ygoresources": 2, "yugipedia": 2}
    assert report["images"]["missing"] == 0 and report["printings"]["missing"] == 0
    assert report["images"]["files_to_fetch"] == 24 and not list(folder.images.iterdir())
    # Only lookups: one batched passcode call, Konami pages, the manifest once, one Yugipedia query.
    assert sorted(set(http.hosts())) == ["ygoprodeck", "ygoresources", "yugipedia"]
    assert [u for u, _ in http.calls].count(art_sources.YGOPRODECK_CARDINFO) == 1
    assert [u for u, _ in http.calls].count(art_sources.YGORESOURCES_MANIFEST) == 1
    assert not [u for u, _ in http.calls if u.startswith(ART) or "images.ygoprodeck.com" in u]


def test_art_version_from_konami_and_ygoresources(folder):
    """RA03-EN019 Collector's Rare has Konami arts 1 and 2; the catalog lists the passcode's image
    (art 1) and an app-made id, so that id is art 2, whose picture comes from YGOResources."""
    http = FakeHttp()
    sync, report = run_sync(folder, {"en": [BIGFOOT]}, http, dry_run=False, high_res=True)
    assert f"{ART}/1/39/78_2.png" in [u for u, _ in http.calls]  # bestTCG missing: bestArt
    assert not [u for u, _ in http.calls if u == API]  # Yugipedia not needed
    assert size_of(folder.images / "253582947_high.jpg") == ("JPEG", (256, 372))
    assert (os.stat(folder.images / "253582947_high.jpg").st_mode & 0o777) == 0o644
    assert size_of(folder.images / "253582947.jpg")[1][0] == image_sync.SMALL_WIDTH
    entry = json.load(open(folder.index))["images"]["253582947_high.jpg"]
    assert entry["source"] == "ygoresources" and entry["url"] == f"{ART}/1/39/78_2.png"
    assert entry["page"].endswith("cid=13978") and "Konami" in entry["attribution"]
    printings = sync.index.data["printings"].values()
    assert {(p["set_code"], p["art_id"], p["konami_id"], p["art_source"]) for p in printings
            if p["image_id"] == 253582947} == {("RA03-EN019", 2, 13978, "konami")}
    # The passcode variants of the same printings are art 1: one catalog variant per Konami art.
    assert {(p["art_id"], p["status"]) for p in printings if p["image_id"] == 43316238} == {(1, "confirmed")}
    assert report["download"]["by_source"]["ygoresources"] == 2


def test_manual_art_override_is_used_and_kept(folder):
    index = SourceIndex(folder.index)
    index.data.setdefault("art_overrides", {})["253582947"] = 1
    index.save()
    sync, _ = run_sync(folder, {"en": [BIGFOOT]}, FakeHttp(), dry_run=True)
    assert json.load(open(folder.index))["art_overrides"] == {"253582947": 1}
    overridden = [p for p in sync.index.data["printings"].values() if p["image_id"] == 253582947]
    assert {(p["art_id"], p["art_source"]) for p in overridden} == {(1, "manual override")}


def test_several_konami_arts_without_certainty_fall_back_and_are_never_guessed(folder):
    """Dark Magician Girl RA03-EN123 has three arts; the app-made id 834052337 next to two
    YGOPRODeck alternate ids cannot be told apart: Yugipedia has no single file either."""
    dmg = card(38033121, "Dark Magician Girl", ygo_images(38033121, 38033123, 38033125), [
        printing("RA03-EN123", "Platinum Secret Rare", 38033123, "(PS)"),
        printing("RA03-EN123", "Platinum Secret Rare", 834052337, "(PS)"),
        printing("RA03-EN123", "Platinum Secret Rare", 38033125, "(PS)"),
    ])
    ALLIMAGES["DarkMagicianGirl-RA03-EN-"] = [
        {"name": f"DarkMagicianGirl-RA03-EN-PlScR-1E{suffix}.png", "url": f"https://ms.yugipedia.com//d{suffix}.png"}
        for suffix in ("", "-2", "-3")]
    try:
        _, report = run_sync(folder, {"en": [dmg]}, FakeHttp(), dry_run=True)
    finally:
        del ALLIMAGES["DarkMagicianGirl-RA03-EN-"]
    assert report["images"]["ambiguous"] == 1
    item = report["ambiguous"][0]
    assert item["image_id"] == 834052337 and "several arts (3, 4, 5)" in item["reason"]


def test_yugipedia_image_for_a_printing_ygoprodeck_lacks(folder):
    http = FakeHttp()
    _, report = run_sync(folder, {"en": [BLACK_ROSE]}, http, dry_run=False, high_res=True)
    lookup = next(params for url, params in http.calls if url == API)
    assert lookup["list"] == "allimages" and lookup["aiprefix"] == "BlackRoseDragon-L5DD-EN-"
    assert "https://ms.yugipedia.com//4/4d/BlackRoseDragon-L5DD-EN-C-1E.png" in [u for u, _ in http.calls]
    # Saved under the stable app paths, as JPEG; the small one scaled to the list width.
    assert size_of(folder.images / "668386086_high.jpg") == ("JPEG", (300, 437))
    assert size_of(folder.images / "668386086.jpg")[1][0] == image_sync.SMALL_WIDTH
    entry = json.load(open(folder.index))["images"]["668386086_high.jpg"]
    assert entry["source"] == "yugipedia" and entry["url"].endswith("BlackRoseDragon-L5DD-EN-C-1E.png")
    assert entry["page"] == "https://yugipedia.com/wiki/File:BlackRoseDragon-L5DD-EN-C-1E.png"
    assert "Yugipedia" in entry["attribution"] and len(entry["sha256"]) == 64
    assert report["download"]["by_source"] == {"ygoprodeck": 2, "ygoresources": 0, "yugipedia": 2}


def test_yugipedia_alternate_artwork_when_konami_is_unavailable(folder):
    """Without the Konami database, RA03-EN019 CR's app-made id is Yugipedia's -AA file."""
    sync, report = run_sync(folder, {"en": [BIGFOOT]}, FakeHttp(), dry_run=True, konami=False)
    assert report["images"]["by_source"]["yugipedia"] == 1 and report["images"]["ambiguous"] == 0
    assert sync.index.lookup("DangerBigfoot-RA03-EN|CR|alt")["file"] == "DangerBigfoot-RA03-EN-CR-1E-AA.png"


def test_several_artworks_without_a_hint_are_reported_ambiguous_not_guessed():
    files = ALLIMAGES["DangerBigfoot-RA03-EN-"]
    chosen, candidates = pick_yugipedia_file("DangerBigfoot-RA03-EN", "CR", files)
    assert chosen is None and candidates == ["DangerBigfoot-RA03-EN-CR-1E-AA.png", "DangerBigfoot-RA03-EN-CR-1E.png"]
    chosen, _ = pick_yugipedia_file("DangerBigfoot-RA03-EN", "UR", files)
    assert chosen["name"] == "DangerBigfoot-RA03-EN-UR-1E.png"
    # Rarity names win over YGOPRODeck codes, which differ from Yugipedia's.
    assert rarity_abbr("Platinum Secret Rare", "(PS)") == "PlScR"
    assert rarity_abbr("Quarter Century Secret Rare", "") == "QCScR"
    assert rarity_abbr("Some New Rare", "(SNR)") == "SNR"


def test_catalog_yugipedia_urls_are_saved_as_real_jpegs(folder):
    """The old feature saved Yugipedia PNGs as .jpg; now they are converted and attributed."""
    _, report = run_sync(folder, {"en": [TELEPORT]}, FakeHttp(), dry_run=False)
    assert size_of(folder.images / "36494597.jpg")[0] == "JPEG"
    assert json.load(open(folder.index))["images"]["36494597.jpg"]["source"] == "yugipedia"
    assert report["printings"]["by_source"]["yugipedia"] == 1


def test_card_without_artwork_uses_its_card_id_like_the_views(folder):
    _, report = run_sync(folder, {"en": [DORIADO]}, FakeHttp(), dry_run=False)
    assert (folder.images / "50208444.jpg").exists()
    assert report["printings"]["by_source"]["ygoresources"] == 1


def test_card_without_artwork_falls_back_to_ygoprodeck_by_passcode(folder):
    http = FakeHttp({art_sources.YGORESOURCES_MANIFEST: HttpResponse(503, {}, b"")})
    two = card(50208444, "Elemental Saga Doriado", [], [printing("BETB-EN028", "Secret Rare", None),
                                                          printing("BETB-EN028", "Ultra Rare", None)])
    _, report = run_sync(folder, {"en": [two]}, http, dry_run=False, yugipedia=False)
    assert "https://images.ygoprodeck.com/images/cards_small/50208444.jpg" in [u for u, _ in http.calls]
    assert [u for u, _ in http.calls].count(art_sources.YGORESOURCES_MANIFEST) == 5  # one try, 4 retries
    assert report["printings"]["by_source"]["ygoprodeck"] == 2


def test_small_and_large_files_come_from_the_matching_ygoprodeck_folders(folder):
    http = FakeHttp()
    run_sync(folder, {"en": [DMG]}, http, dry_run=False, high_res=True)
    assert size_of(folder.images / "38033122.jpg")[1] == (160, 230)
    assert size_of(folder.images / "38033122_high.jpg")[1] == (600, 870)
    urls = [u for u, _ in http.calls]
    assert f"{YGO}/cards_small/38033125.jpg" in urls and f"{YGO}/cards/38033125.jpg" in urls


# --------------------------------------------------------------------------- local files


def test_valid_files_are_kept_broken_ones_repaired_and_unknown_ones_listed_local_only(folder):
    original = picture(color=(1, 2, 3))
    (folder.images / "38033121.jpg").write_bytes(original)
    (folder.images / "38033122.jpg").write_bytes(b"<html>rate limited</html>")  # old feature kept these forever
    (folder.images / "38033123.jpg").write_bytes(picture()[:200])  # truncated download
    upload = picture(color=(9, 9, 9))
    (folder.images / "654083332.jpg").write_bytes(upload)  # an app-made artwork id no catalog knows
    (folder.images / "44508096.png").write_bytes(picture("PNG"))
    http = FakeHttp()
    _, report = run_sync(folder, {"en": [DMG]}, http, dry_run=False)
    assert (folder.images / "38033121.jpg").read_bytes() == original
    assert f"{YGO}/cards_small/38033121.jpg" not in [u for u, _ in http.calls]
    assert size_of(folder.images / "38033122.jpg")[0] == "JPEG"
    assert size_of(folder.images / "38033123.jpg")[0] == "JPEG"
    assert report["images"]["repair"] == 2
    assert (folder.images / "654083332.jpg").read_bytes() == upload
    local = {f for item in report["local_only"] for f in item["files"]}
    assert local == {"654083332.jpg", "44508096.png"} and report["images"]["local_only_unreferenced"] == 2


def test_printing_only_id_with_a_local_upload_is_local_only_and_not_looked_up(folder):
    upload = picture(color=(5, 5, 5))
    (folder.images / "668386086.jpg").write_bytes(upload)
    http = FakeHttp()
    _, report = run_sync(folder, {"en": [BLACK_ROSE]}, http, dry_run=False)
    assert not [u for u, _ in http.calls if u == API]
    assert (folder.images / "668386086.jpg").read_bytes() == upload
    assert report["images"]["local_only"] == 1 and report["printings"]["local_only"] == 1


def test_collection_image_ids_are_included(folder):
    collection = Collection(name="Main", cards=[CollectionCard(card_id=73580471, name="Black Rose Dragon", variants=[
        CollectionVariant(variant_id="v1", set_code="L5DD-ENS02", rarity="Common", image_id=668386086)])])
    plan = build_plan({"en": []}, {"main.json": collection})
    assert plan.targets[668386086].printings[0].origin == "collection:main.json"


def test_write_never_replaces_a_valid_file_that_appeared_meanwhile(folder):
    sync = ImageSync(no_sleep_fetcher(FakeHttp()), images_dir=str(folder.images), index=SourceIndex(folder.index))
    first = picture(color=(7, 7, 7))
    (folder.images / "1.jpg").write_bytes(first)
    assert sync._write("1.jpg", picture()) is False
    assert (folder.images / "1.jpg").read_bytes() == first


# --------------------------------------------------------------------------- politeness and resume


def test_rate_limits_back_off_and_honour_retry_after(folder):
    url = f"{YGO}/cards_small/38033121.jpg"
    http = FakeHttp({url: [HttpResponse(429, {"Retry-After": "7"}, b""), HttpResponse(503, {}, b"")]})
    sync = ImageSync(no_sleep_fetcher(http), images_dir=str(folder.images), index=SourceIndex(folder.index))
    response = asyncio.run(sync.fetcher.get(url))
    assert response.status == 200 and [u for u, _ in http.calls] == [url] * 3
    assert 7.0 in sync.fetcher.slept and 4.0 in sync.fetcher.slept  # Retry-After, then 2**2


def test_mediawiki_maxlag_is_retried(folder):
    lag = HttpResponse(200, {"Retry-After": "5"}, json.dumps({"error": {"code": "maxlag", "info": "lagged"}}).encode())
    http = FakeHttp({API: [lag]})
    sync, report = run_sync(folder, {"en": [BLACK_ROSE]}, http, dry_run=True)
    assert len([u for u, _ in http.calls if u == API]) == 2 and 5.0 in sync.fetcher.slept
    assert report["images"]["by_source"]["yugipedia"] == 1


def test_gives_up_after_retries_and_reports_the_failure(folder):
    url = f"{YGO}/cards_small/38033121.jpg"
    http = FakeHttp({url: HttpResponse(503, {}, b"")})
    _, report = run_sync(folder, {"en": [card(38033121, "Dark Magician Girl", ygo_images(38033121), [])]}, http,
                         dry_run=False)
    assert report["download"]["failed"] == 1 and report["failed"][0]["error"] == "HTTP 503"
    assert [u for u, _ in http.calls].count(url) == 5 and not (folder.images / "38033121.jpg").exists()


def test_minimum_interval_per_host_and_unknown_hosts_refused():
    clock = [100.0]
    slept: List[float] = []

    async def sleep(seconds):
        slept.append(seconds)
        clock[0] += seconds

    fetcher = PoliteFetcher(FakeHttp(), sleep=sleep, clock=lambda: clock[0])

    async def three():
        for _ in range(3):
            await fetcher.get(API, {"maxlag": "5", "format": "json", "action": "query", "aiprefix": "x"})
        with pytest.raises(ValueError):
            await fetcher.get("https://example.org/a.jpg")

    asyncio.run(three())
    assert slept == [1.0, 1.0]  # Yugipedia: one request per second
    assert fetcher.host_limits["yugipedia"][0] == 1 and fetcher.host_limits["ygoprodeck"][0] <= 4


def test_resume_skips_done_files_and_cached_lookups(folder):
    catalog = {"en": [DMG, BLACK_ROSE]}
    _, first = run_sync(folder, catalog, FakeHttp(), dry_run=False, max_downloads=3)
    assert first["download"]["downloaded"] == 3 and first["download"]["stopped_early"]
    http = FakeHttp()
    _, second = run_sync(folder, catalog, http, dry_run=False)
    assert second["images"]["present_files"] == 3 and second["download"]["downloaded"] == 5
    # Every lookup came from the index: passcodes, Konami page, manifest cache, Yugipedia.
    lookups = {API, art_sources.YGOPRODECK_CARDINFO, art_sources.YGORESOURCES_MANIFEST}
    assert not [u for u, _ in http.calls if u in lookups]
    assert len(json.load(open(folder.index))["images"]) == 8


def test_lookup_budget_default_from_the_environment(monkeypatch):
    monkeypatch.setenv(image_sync.MAX_LOOKUPS_ENV, "0")
    assert image_sync.configured_max_lookups() == 0
    monkeypatch.setenv(image_sync.MAX_LOOKUPS_ENV, "many")
    assert image_sync.configured_max_lookups() is None


def test_user_agent_names_the_app(monkeypatch):
    monkeypatch.delenv(image_sync.USER_AGENT_ENV, raising=False)
    assert image_sync.configured_user_agent().startswith("OpenYuGi/")
    monkeypatch.setenv(image_sync.USER_AGENT_ENV, "my-instance (contact: admin)")
    assert image_sync.configured_user_agent() == "OpenYuGi/1.0 my-instance (contact: admin)"


def test_attribution_for_detail_views(folder):
    index = SourceIndex(folder.index)
    index.record("668386086_high.jpg", "yugipedia", "https://ms.yugipedia.com//x.png", b"x",
                 page="https://yugipedia.com/wiki/File:x.png")
    index.save()
    info = image_sync.attribution_for(668386086, True, index_path=folder.index)
    assert info["source"] == "yugipedia" and info["url"].endswith("File:x.png")
    fallback = image_sync.attribution_for(1, True, index_path=folder.index, fallback_url=f"{YGO}/cards/1.jpg")
    assert fallback["source"] == "ygoprodeck"
    assert image_sync.attribution_for(2, True, index_path=folder.index) is None


# --------------------------------------------------------------------------- the API


@pytest.mark.parametrize("name", ["89631139.jpg", "89631139_high.jpg", "44508096.png"])
def test_image_names_accepted(name):
    validate_image_filename(name)


@pytest.mark.parametrize("name", ["../config.json", "..", "a.jpg", "1.jpeg", "1.jpg.png", "1_low.jpg", "-1.jpg",
                                  "1.JPG", " 1.jpg", "1.jpg/", "1234567890123.jpg", "", ".jpg"])
def test_image_names_refused(name):
    with pytest.raises(ValueError):
        validate_image_filename(name)


@pytest.fixture
def api(tmp_path, monkeypatch):
    from tests.api_coverage_helpers import build_env
    from fastapi import FastAPI
    from fastapi.testclient import TestClient

    from src.api import routes
    from src.api.auth import Principal, get_principal
    from src.core.audit import audit

    build_env(tmp_path, monkeypatch)
    images = tmp_path / "images"
    images.mkdir()
    monkeypatch.setattr(image_sync, "IMAGES_DIR", str(images))
    monkeypatch.setattr(image_sync, "INDEX_FILE", str(tmp_path / "image_sources.json"))
    job = image_sync.SyncJob()
    monkeypatch.setattr(image_sync, "sync_job", job)
    http = FakeHttp()
    monkeypatch.setattr(image_sync, "AiohttpClient", lambda user_agent: SimpleNamespace(
        get=http.get, close=lambda: asyncio.sleep(0), user_agent=user_agent))
    monkeypatch.setattr(job, "_make", lambda options, client=None: (
        ImageSync(no_sleep_fetcher(http), manifest_path=str(tmp_path / "manifest.json")), None))

    async def inputs():
        return {"en": [BLACK_ROSE]}, {}

    monkeypatch.setattr(job, "load_inputs", inputs)
    app = FastAPI()
    app.include_router(routes.router)
    app.dependency_overrides[get_principal] = lambda: Principal(kind="user", name="admin", scope="admin")
    with TestClient(app) as client:
        yield SimpleNamespace(client=client, images=images, http=http, tmp=tmp_path)
    audit.set_directory(None)


def test_get_image_serves_only_files_from_the_images_folder(api):
    (api.images / "654083332.jpg").write_bytes(picture())
    (api.images / "44508096.png").write_bytes(picture("PNG"))
    (api.images / "7.jpg").write_bytes(b"not an image")
    (api.tmp / "secret.jpg").write_bytes(picture())
    os.symlink(api.tmp / "secret.jpg", api.images / "8.jpg")
    r = api.client.get("/api/v1/images/654083332.jpg")
    assert r.status_code == 200 and r.headers["content-type"] == "image/jpeg" and r.content.startswith(b"\xff\xd8")
    assert api.client.get("/api/v1/images/44508096.png").headers["content-type"] == "image/png"
    assert api.client.get("/api/v1/images/1.jpg").status_code == 404
    assert api.client.get("/api/v1/images/7.jpg").status_code == 404
    assert api.client.get("/api/v1/images/8.jpg").status_code == 404  # symlink out of the folder
    for bad in ("..%2Fsecret.jpg", "secret.jpg", "1.jpeg", "%2E%2E", "1.jpg%00.png"):
        assert api.client.get(f"/api/v1/images/{bad}").status_code in (400, 404), bad
    assert api.client.get("/api/v1/images/../images/1.jpg").status_code == 404


def test_sync_api_dry_run_then_download_with_history(api):
    from tests.api_coverage_helpers import history

    r = api.client.post("/api/v1/images/sync", json={"wait": True})
    assert r.status_code == 200
    report = r.json()["report"]
    assert report["dry_run"] and report["images"]["by_source"]["yugipedia"] == 1 and not list(api.images.iterdir())
    assert api.client.get("/api/v1/images/sync").json()["report"]["dry_run"] is True
    assert api.client.post("/api/v1/images/sync", json={"bogus": 1}).status_code == 422

    r = api.client.post("/api/v1/images/sync", json={"wait": True, "dry_run": False, "high_res": True})
    assert r.json()["report"]["download"]["downloaded"] == 4
    assert sorted(p.name for p in api.images.iterdir()) == [
        "668386086.jpg", "668386086_high.jpg", "73580471.jpg", "73580471_high.jpg"]
    assert api.client.get("/api/v1/images/668386086_high.jpg").headers["x-image-source"] == "yugipedia"
    entries = history("images")
    assert entries and entries[0]["action"] == "sync"


def test_sync_api_refuses_a_second_run(api):
    image_sync.sync_job.running = True
    try:
        assert api.client.post("/api/v1/images/sync", json={}).status_code == 409
    finally:
        image_sync.sync_job.running = False
    r = api.client.post("/api/v1/images/sync", json={})  # background
    assert r.status_code == 202


# --------------------------------------------------------------------------- MCP


from tests.test_mcp_server import _call, _data, _error, app_env, run as run_async  # noqa: E402,F401


def test_mcp_image_tools_against_the_real_app(app_env, tmp_path, monkeypatch):
    images = tmp_path / "card_images"
    images.mkdir()
    (images / "654083332.jpg").write_bytes(picture())
    monkeypatch.setattr(image_sync, "IMAGES_DIR", str(images))
    monkeypatch.setattr(image_sync, "INDEX_FILE", str(tmp_path / "image_sources.json"))
    job = image_sync.SyncJob()
    monkeypatch.setattr(image_sync, "sync_job", job)
    http = FakeHttp()
    monkeypatch.setattr(job, "_make", lambda options, client=None: (
        ImageSync(no_sleep_fetcher(http), manifest_path=str(tmp_path / "manifest.json")), None))

    async def inputs():
        return {"en": [BIGFOOT]}, {}

    monkeypatch.setattr(job, "load_inputs", inputs)
    whoami = _data(run_async(_call(app_env.api("read"), "info_whoami")))
    assert whoami["features"]["images"] is True

    report = _data(run_async(_call(app_env.api("admin"), "images_sync")))["report"]
    assert report["dry_run"] and sum(report["images"]["by_source"].values()) >= 1
    assert report["local_only"][0]["files"] == ["654083332.jpg"]
    assert "admin" in _error(run_async(_call(app_env.api("write"), "images_sync")))
    denied = run_async(_call(app_env.api("write"), "images_sync_status"))
    assert denied.is_error
    assert _data(run_async(_call(app_env.api("admin"), "images_sync_status")))["report"]["dry_run"] is True

    # Copy a local-only file with a read key: only into the MCP output folder, never replacing.
    info = _data(run_async(_call(app_env.api("read"), "images_get", {"filename": "654083332.jpg"})))
    assert info["saved"] is False and info["download"]["url"].endswith("/api/v1/images/654083332.jpg")
    out = tmp_path / "out"
    out.mkdir()
    saved = _data(run_async(_call(app_env.api("read"), "images_get", {"filename": "654083332.jpg"},
                                  output_dir=str(out))))
    assert saved["saved"] and (out / "654083332.jpg").read_bytes() == (images / "654083332.jpg").read_bytes()
    again = run_async(_call(app_env.api("read"), "images_get", {"filename": "654083332.jpg"}, output_dir=str(out)))
    assert "already exists" in _error(again)
    for bad in ("../x.jpg", "x.jpg", "1.jpeg"):
        assert run_async(_call(app_env.api("read"), "images_get", {"filename": bad}, output_dir=str(out))).is_error
    missing = run_async(_call(app_env.api("read"), "images_get", {"filename": "1.jpg"}, output_dir=str(out)))
    assert "404" in _error(missing) and sorted(p.name for p in out.iterdir()) == ["654083332.jpg"]


# --------------------------------------------------------------------------- art sources


def test_konami_page_parser_on_a_saved_page():
    rows = parse_konami_card_page(KONAMI_PAGES[13978])
    assert [(r.art_id, r.set_code, r.rarity) for r in rows] == [
        (1, "RA03-EN019", "Super Rare"), (2, "RA03-EN019", "Super Rare"),
        (1, "RA03-EN019", "COLLECTOR'S RARE"), (2, "RA03-EN019", "COLLECTOR'S RARE"),
        (1, "CYHO-EN082", "Secret Rare")]
    assert rows[0].pack == "QUARTER CENTURY BONANZA" and rows[-1].date == "2018-07-27"
    assert art_sources.arts_for_printing(rows, "RA03-DE019", "Collector's Rare") == {1, 2}  # region ignored
    assert art_sources.arts_for_printing(rows, "CYHO-EN082", "Secret Rare") == {1}
    assert parse_konami_card_page("<html>Access denied</html>") == []


def test_choose_art_only_when_certain():
    choose = art_sources.choose_art
    assert choose({1}, 668386086, (668386086,), 73580471, (73580471,))[0] == 1
    assert choose({1, 2}, 253582947, (43316238, 253582947), 43316238, (43316238,))[0] == 2
    assert choose({1, 2}, 43316238, (43316238, 253582947), 43316238, (43316238,))[0] == 1
    assert choose({1, 2}, 253582947, (253582947,), 43316238, (43316238,))[0] is None  # which one?
    assert choose({3, 4, 5}, 834052337, (38033123, 834052337, 38033125), 38033121, (38033121, 38033123, 38033125))[0] is None
    assert choose(set(), 1, (1,), 1, ())[0] is None


def test_manifest_is_fetched_once_slimmed_and_only_trusts_ygoresources_paths(folder):
    http = FakeHttp()
    sources = art_sources.ArtSources(no_sleep_fetcher(http), SourceIndex(folder.index), manifest_path=folder.manifest)
    assert run_async(sources.art_url(13978, 1)) == f"{ART}/1/39/78_1.png"  # bestTCG first
    assert run_async(sources.art_url(13978, 2)) == f"{ART}/1/39/78_2.png"  # then bestArt
    assert run_async(sources.art_url(666, 1)) is None  # not a YGOResources host
    cached = json.load(open(folder.manifest))
    assert set(cached) == {"fetched_at", "source", "cards"} and "idx" not in json.dumps(cached)
    again = art_sources.ArtSources(no_sleep_fetcher(http), SourceIndex(folder.index), manifest_path=folder.manifest)
    assert run_async(again.art_url(23350, 1)) == f"{ART}/2/33/50_1.png"
    assert [u for u, _ in http.calls].count(art_sources.YGORESOURCES_MANIFEST) == 1


def test_konami_is_never_asked_and_the_other_sources_still_work(folder):
    http = FakeHttp()
    two = [BIGFOOT, card(73580471, "Black Rose Dragon", ygo_images(73580471),
                         [printing("L5DD-ENS02", "Common", 668386086)])]
    sync, report = run_sync(folder, {"en": two}, http, stored_rows=False, dry_run=True)
    assert "konami" not in http.hosts() and report["images"]["by_source"]["yugipedia"] == 2
    assert not sync.index.data["konami_cards"]


def test_unknown_passcodes_are_looked_up_one_by_one_and_remembered(folder):
    custom = card(912345678, "My Custom Card", [], [printing("CUST-EN001", "Common", None)])
    http = FakeHttp()
    sync, report = run_sync(folder, {"en": [DORIADO, custom]}, http, dry_run=True, yugipedia=False)
    calls = [p["id"] for u, p in http.calls if u == art_sources.YGOPRODECK_CARDINFO]
    assert calls == ["50208444"]  # a 9-digit custom id is never sent
    assert sync.index.data["konami_ids"]["912345678"]["reason"] == "custom card id"
    http = FakeHttp()
    asyncio.run(art_sources.ArtSources(no_sleep_fetcher(http), SourceIndex(str(folder.tmp / "i2.json")))
                .konami_ids([50208444, 483, 43316238]))
    calls = [p["id"] for u, p in http.calls if u == art_sources.YGOPRODECK_CARDINFO]
    assert calls == ["483,43316238,50208444", "483", "43316238,50208444"]  # 400: split in halves
    assert sync.index.data["konami_ids"]["912345678"]["konami_id"] is None
    assert report["images"]["missing"] == 1 and "no Konami id" in report["missing"][0]["reason"]


def test_lookup_budget_leaves_the_rest_pending_for_the_next_run(folder):
    http = FakeHttp()
    _, first = run_sync(folder, {"en": [BIGFOOT, DORIADO]}, http, dry_run=True, max_lookups=1)
    assert first["requests"]["lookups"] == 1 and first["images"]["pending"] >= 1
    _, second = run_sync(folder, {"en": [BIGFOOT, DORIADO]}, http, dry_run=True)
    assert second["images"]["pending"] == 0 and second["images"]["by_source"]["ygoresources"] == 2


def test_real_client_reads_the_whole_body_and_caps_it(monkeypatch):
    """aiohttp's read(n) returns what arrived so far; a Konami page came back cut at 5 KB."""
    from aiohttp import web
    from aiohttp.test_utils import TestServer

    from src.services import remote_picture
    monkeypatch.setattr(remote_picture, "is_public", lambda address: True)  # the test server is on this computer
    body = b"x" * 300_000

    async def handler(request):
        response = web.StreamResponse()
        await response.prepare(request)
        for start in range(0, len(body), 4096):
            await response.write(body[start:start + 4096])
        return response

    async def main():
        app = web.Application()
        app.router.add_get("/page", handler)
        async with TestServer(app, host="127.0.0.1") as server:
            client = image_sync.AiohttpClient("OpenYuGi/test")
            try:
                full = await client.get(str(server.make_url("/page")))
                capped = await client.get(str(server.make_url("/page")), max_bytes=10_000)
            finally:
                await client.close()
        return full, capped

    full, capped = asyncio.run(main())
    assert full.body == body and 10_000 < len(capped.body) < 300_000


# --------------------------------------------------------------------------- art per printing (round 2)

# Dark Magician as the real catalog has it: every printing below points to the passcode image.
DM = card(46986414, "Dark Magician", ygo_images(46986414, 46986415), [
    printing("SDY-006", "Ultra Rare", 46986414),
    printing("LOB-EN005", "Ultra Rare", 46986414),
    printing("RA04-EN001", "Quarter Century Secret Rare", 46986414),
    printing("RA04-EN106", "Platinum Secret Rare", 46986414),
    printing("DUSA-EN100", "Ultra Rare", 46986414),
    printing("MVP1-ENGV3", "Gold Secret Rare", 46986414),
    printing("LC01-EN005", "Ultra Rare", 46986415),
    printing("NOPE-EN001", "Common", 46986414),
])


def test_konami_fixtures_give_the_art_per_printing():
    dm = parse_konami_card_page(KONAMI_PAGES[4041])
    bewd = parse_konami_card_page(KONAMI_PAGES[4007])
    assert len(dm) == 79 and len(bewd) == 84
    assert art_sources.arts_for_printing(dm, "LOB-EN005", "Ultra Rare") == {2}
    assert art_sources.arts_for_printing(dm, "RA04-EN001", "Quarter Century Secret Rare") == {15}
    assert art_sources.arts_for_printing(dm, "RA04-EN106", "Platinum Secret Rare") == {3, 6, 7, 8, 9}
    assert art_sources.arts_for_printing(bewd, "LOB-EN001", "Ultra Rare") == {2}
    assert art_sources.arts_for_printing(bewd, "SDK-001", "Ultra Rare") == {1}


@pytest.mark.parametrize("code, catalog_rarity, konami, art", [
    ("MVP1-ENGV3", "Gold Secret Rare", "alias:goldsecret", 7),
    ("DUSA-EN100", "Ultra Rare", "alias:ultrarareduelistsagaversion", 1),
])
def test_rarity_names_are_normalised_to_konamis(code, catalog_rarity, konami, art):
    rows = parse_konami_card_page(KONAMI_PAGES[4041])
    match = art_sources.match_printing(rows, code, catalog_rarity)
    assert match.how == konami and match.arts == {art}
    bewd = parse_konami_card_page(KONAMI_PAGES[4007])
    assert art_sources.match_printing(bewd, "GFP2-EN175", "Ghost/Gold Rare").arts == {1}
    assert art_sources.match_printing(bewd, "MVP1-ENGV4", "Gold Secret Rare").arts == {8}


def test_set_code_alone_when_all_its_rows_share_one_art():
    rows = [art_sources.KonamiPrint(4, "LC01-EN005", "Ultra Rare"),
            art_sources.KonamiPrint(4, "LC01-EN005", "Quarter Century Secret Rare")]
    match = art_sources.match_printing(rows, "LC01-EN005", "Some Future Rare")
    assert match.arts == {4} and match.how == "set code"
    rows.append(art_sources.KonamiPrint(5, "LC01-EN005", "Secret Rare"))
    unmatched = art_sources.match_printing(rows, "LC01-EN005", "Some Future Rare")
    assert unmatched.arts == set() and unmatched.konami_rarities == (
        "Quarter Century Secret Rare", "Secret Rare", "Ultra Rare")


def test_multi_art_printings_count_as_resolved_only_when_their_art_is_confirmed(folder):
    sync, report = run_sync(folder, {"en": [DM]}, FakeHttp(), dry_run=True)
    p = report["printings"]
    # SDY-006 (art 1) and DUSA-EN100 (alias, art 1) are confirmed; LOB-EN005 (art 2), RA04-EN001 (15),
    # RA04-EN106 (3, 6-9: none of them the passcode image), MVP1-ENGV3 (7) and LC01-EN005 (an
    # alternate id where Konami lists art 4: unknown which) are not.
    assert p["by_source"]["ygoprodeck"] == 2 and p["by_source"]["ygoresources"] == 3 and p["art_applied"] == 3
    assert p["art_mismatch"] == 1 and p["unverified"] == 1 and p["unmatched"] == 1  # RA04-EN106: 5 arts
    mismatch = {m["set_code"]: m for m in report["printings_art_mismatch"]}
    assert mismatch["LOB-EN005"]["arts"] == [2] and mismatch["RA04-EN001"]["arts"] == [15]
    assert mismatch["LOB-EN005"]["art_images"] == {"2": f"{ART}/0/40/41_2.png"}
    assert mismatch["RA04-EN106"]["arts"] == [3, 6, 7, 8, 9]
    assert report["printings_unmatched"][0]["set_code"] == "NOPE-EN001"
    assert report["art_check"]["unmatched_rarities"] == {"Common -> no row for the set code": 1}
    stored = {v["set_code"]: v for v in sync.index.data["printings"].values()}
    assert stored["LOB-EN005"]["art_id"] == 2 and stored["SDY-006"]["status"] == "confirmed"
    assert stored["DUSA-EN100"]["matched_by"] == "alias:ultrarareduelistsagaversion"
    total = sum(p["by_source"].values()) + sum(p[k] for k in ("missing", "ambiguous", "pending", "local_only",
                                                              "art_mismatch", "unverified", "unmatched"))
    assert total == report["catalog"]["printings"] == 8


def test_alternate_id_where_konami_lists_only_art_1_is_a_mismatch(folder):
    dm = card(46986414, "Dark Magician", ygo_images(46986414, 46986415), [printing("SDY-006", "Ultra Rare", 46986415)])
    _, report = run_sync(folder, {"en": [dm]}, FakeHttp(), dry_run=True)
    assert report["printings"]["art_applied"] == 1
    assert "only art 1" in report["printings_art_mismatch"][0]["reason"]


def test_art_check_without_stored_konami_rows_is_unverified_not_resolved(folder):
    _, report = run_sync(folder, {"en": [DM]}, FakeHttp(), stored_rows=False, dry_run=True)
    assert report["printings"]["unverified"] == 8 and sum(report["printings"]["by_source"].values()) == 0
    assert report["art_check"]["pending"] == 1


def test_many_passcodes_use_ygoprodecks_full_list_once(folder):
    cards = [card(1000 + i, f"Card {i}", ygo_images(1000 + i), []) for i in range(250)] + [DM]
    full = {"data": [{"id": 46986420, "card_images": [{"id": 46986414}, {"id": 46986420}],
                      "misc_info": [{"konami_id": 4041}]}]}
    http = FakeHttp({art_sources.YGOPRODECK_CARDINFO: HttpResponse(200, {}, json.dumps(full).encode())})
    sync, _ = run_sync(folder, {"en": cards}, http, dry_run=True, yugipedia=False)
    calls = [p for u, p in http.calls if u == art_sources.YGOPRODECK_CARDINFO]
    assert calls == [{"misc": "yes"}]
    ids = sync.index.data["konami_ids"]
    assert ids["46986414"]["konami_id"] == 4041  # found through the card's image ids
    assert ids["1000"] == {**ids["1000"], "konami_id": None, "ygoprodeck": False}


def test_a_file_the_sync_wrote_from_another_art_is_replaced_with_a_backup(folder):
    old = picture(color=(1, 1, 1))
    (folder.images / "253582947.jpg").write_bytes(old)
    index = SourceIndex(folder.index)
    index.record("253582947.jpg", "ygoresources", f"{ART}/1/39/78_1.png", old, art=1)  # written for art 1
    index.save()
    _, dry = run_sync(folder, {"en": [BIGFOOT]}, FakeHttp(), dry_run=True)
    assert dry["images"]["replace"] == 1 and dry["would_replace"][0]["now"] == f"{ART}/1/39/78_2.png"
    assert (folder.images / "253582947.jpg").read_bytes() == old
    _, report = run_sync(folder, {"en": [BIGFOOT]}, FakeHttp(), dry_run=False)
    assert size_of(folder.images / "253582947.jpg")[1] == (image_sync.SMALL_WIDTH, 244)
    backups = list((folder.images / image_sync.REPLACED_DIR).iterdir())
    assert len(backups) == 1 and backups[0].read_bytes() == old and backups[0].name.startswith("253582947.jpg.")
    assert json.load(open(folder.index))["images"]["253582947.jpg"]["source"] == "ygoresources"
    assert report["replaced"][0]["file"] == "253582947.jpg"


def test_files_not_written_by_the_sync_and_overrides_are_never_replaced(folder):
    upload = picture(color=(2, 2, 2))
    (folder.images / "253582947.jpg").write_bytes(upload)  # not in the index: unknown art, kept
    _, report = run_sync(folder, {"en": [BIGFOOT]}, FakeHttp(), dry_run=False)
    assert (folder.images / "253582947.jpg").read_bytes() == upload and report["images"]["replace"] == 0
    index = SourceIndex(folder.index)
    index.record("253582947.jpg", "ygoresources", f"{ART}/1/39/78_2.png", upload, art=1)
    index.data["art_overrides"]["253582947"] = 2
    index.save()
    _, again = run_sync(folder, {"en": [BIGFOOT]}, FakeHttp(), dry_run=False)
    assert (folder.images / "253582947.jpg").read_bytes() == upload and again["images"]["replace"] == 0


def test_views_on_demand_downloads_are_checked_and_polite(tmp_path, monkeypatch):
    """R1-06: image_manager.download_batch goes through the sync's fetcher and write."""
    from src.services.image_manager import ImageManager

    http = FakeHttp({"https://example.org/broken.jpg": HttpResponse(200, {}, b"<html>error</html>")})
    seen_agents = []

    class Client:
        def __init__(self, user_agent):
            seen_agents.append(user_agent)

        get = http.get

        async def close(self):
            pass

    monkeypatch.setattr(image_sync, "AiohttpClient", Client)
    manager = ImageManager(str(tmp_path))
    keep = picture(color=(3, 3, 3))
    (tmp_path / "1.jpg").write_bytes(keep)
    (tmp_path / "2.jpg").write_bytes(b"")  # broken: fetched again
    progress = []
    asyncio.run(manager.download_batch({
        1: f"{YGO}/cards_small/1.jpg", 2: f"{YGO}/cards_small/2.jpg",
        3: "https://ms.yugipedia.com//a/x.png", 4: "https://example.org/broken.jpg"}, progress_callback=progress.append))
    assert (tmp_path / "1.jpg").read_bytes() == keep
    assert size_of(tmp_path / "2.jpg")[0] == "JPEG" and size_of(tmp_path / "3.jpg")[0] == "JPEG"  # PNG converted
    assert not (tmp_path / "4.jpg").exists()  # an HTML body is never saved
    assert seen_agents and seen_agents[0].startswith("OpenYuGi/") and progress[-1] == 1.0
    assert f"{YGO}/cards_small/1.jpg" not in [u for u, _ in http.calls]
    assert asyncio.run(manager.ensure_image(5, f"{YGO}/cards/5.jpg", high_res=True)) == str(tmp_path / "5_high.jpg")
    assert asyncio.run(manager.ensure_image(6, "https://example.org/broken.jpg")) is None


def test_only_a_picture_that_the_owner_linked_may_be_tiny(tmp_path, monkeypatch):
    from src.services.ygo_api import ygo_service

    own = {"id": 900000001, "card_images": [{"id": 900000002}]}
    doc = {"languages": {"en": {"cards": {"900000001": {"card": own}, "5": {"fields": {"name": "Changed"}}}}}}
    monkeypatch.setattr(ygo_service, "overlay", SimpleNamespace(load_with_fallback=lambda: (doc, None)))
    tiny = picture(size=(40, 58))
    keep = lambda number, url: image_sync.store_picture(str(tmp_path), f"{number}.jpg", tiny, False, url)  # noqa: E731
    assert not keep(5, f"{YGO}/cards_small/5.jpg") and not keep(6, "https://ms.yugipedia.com/a.png")
    assert keep(900000001, "https://example.org/a.jpg") and keep(900000002, "https://ms.yugipedia.com/a.png")
    assert sorted(one.name for one in tmp_path.iterdir()) == ["900000001.jpg", "900000002.jpg"]


def test_a_picture_without_a_number_does_not_stop_the_others(tmp_path, monkeypatch, caplog):
    """An old scan had no picture number; the whole page of pictures was given up."""
    from src.services.image_manager import ImageManager

    http = FakeHttp()

    class Client:
        def __init__(self, user_agent):
            self.get = http.get

        async def close(self):
            pass

    monkeypatch.setattr(image_sync, "AiohttpClient", Client)
    progress = []
    asyncio.run(ImageManager(str(tmp_path)).download_batch({
        1: f"{YGO}/cards_small/1.jpg", None: f"{YGO}/cards_small/2.jpg", "x": f"{YGO}/cards_small/3.jpg", 4: None,
        5: f"{YGO}/cards_small/5.jpg"}, progress_callback=progress.append))
    assert sorted(path.name for path in tmp_path.iterdir()) == ["1.jpg", "5.jpg"]
    assert progress[-1] == 1.0 and len(http.calls) == 2
    assert [text for text in caplog.messages if "Image None" in text]


def test_confirmed_art_is_shown_for_the_printing(folder, monkeypatch):
    """Round 3: LOB-EN005 shows Konami art 2 through its own stable file; the catalog is unchanged."""
    monkeypatch.setattr(image_sync, "IMAGES_DIR", str(folder.images))
    _, report = run_sync(folder, {"en": [DM]}, FakeHttp(), dry_run=False)
    art2 = image_sync.art_image_id(4041, 2)
    assert art2 == 1_000_404_102 and (folder.images / f"{art2}.jpg").exists()
    assert json.load(open(folder.index))["images"][f"{art2}.jpg"]["art"] == 2
    shown = image_sync.display_image_id(46986414, "LOB-EN005", "Ultra Rare", 46986414, index_path=folder.index)
    assert shown == art2
    assert image_sync.display_image_id(46986414, "SDY-006", "Ultra Rare", 46986414, index_path=folder.index) == 46986414
    assert report["printings"]["art_applied"] >= 1 and DM.card_sets[1].image_id == 46986414


def test_a_url_change_alone_replaces_nothing(folder):
    run_sync(folder, {"en": [BIGFOOT]}, FakeHttp(), dry_run=False)
    index = json.load(open(folder.index))
    for entry in index["images"].values():
        entry["url"] = entry["url"].replace("ygoresources.com", "ygoresources.net").replace("ygoprodeck.com", "ygoprodeck.org")
    json.dump(index, open(folder.index, "w"))
    _, report = run_sync(folder, {"en": [BIGFOOT]}, FakeHttp(), dry_run=False)
    assert report["images"]["replace"] == 0 and not (folder.images / image_sync.REPLACED_DIR).exists()


@pytest.mark.parametrize("to, comes", [("/end", True), ("//other.test/end", False), ("/round", False)])
def test_with_allowed_addresses_every_redirect_is_checked(monkeypatch, to, comes):
    from aiohttp import web
    from aiohttp.test_utils import TestServer

    from src.services import remote_picture
    monkeypatch.setattr(remote_picture, "is_public", lambda address: True)  # the test server is on this computer
    asked = []

    async def handler(request):
        asked.append(request.path)
        if request.path == "/end":
            return web.Response(body=b"picture")
        raise web.HTTPFound(to if request.path == "/start" else "/round")

    async def main():
        app = web.Application()
        app.router.add_get("/{path}", handler)
        async with TestServer(app, host="127.0.0.1") as server:
            client = image_sync.AiohttpClient("OpenYuGi/test", allowed=lambda url: url.startswith(str(server.make_url("/"))))
            try:
                return await client.get(str(server.make_url("/start")))
            finally:
                await client.close()

    if comes:
        assert asyncio.run(main()).body == b"picture" and asked == ["/start", "/end"]
    else:
        with pytest.raises(image_sync.WrongAddress):
            asyncio.run(main())
        assert asked == (["/start"] if "other" in to else ["/start", *["/round"] * image_sync.MAX_REDIRECTS])


DM_UNLISTED = card(46986414, "Dark Magician", ygo_images(46986414, 46986415), [printing("NOPE-EN001", "Common", 46986414, "(C)")])


def _nope_files(*suffixes):
    return [{"name": f"DarkMagician-NOPE-EN-C-1E{s}.png", "url": f"https://ms.yugipedia.com//9/9a/DarkMagician-NOPE-EN-C-1E{s}.png"}
            for s in suffixes]


def test_a_printing_konami_does_not_list_takes_yugipedias_picture_before_the_default_art(folder, monkeypatch):  # #628
    monkeypatch.setattr(image_sync, "IMAGES_DIR", str(folder.images))
    monkeypatch.setitem(ALLIMAGES, "DarkMagician-NOPE-EN-", _nope_files(""))
    sync, report = run_sync(folder, {"en": [DM_UNLISTED]}, FakeHttp(), dry_run=False)
    shown = image_sync.display_image_id(46986414, "NOPE-EN001", "Common", 46986414, index_path=folder.index)
    assert shown != 46986414 and (folder.images / f"{shown}.jpg").exists()
    assert report["printings"]["yugipedia_fallback"] == 1 and report["printings"]["unmatched"] == 0
    assert report["printings_yugipedia"][0]["set_code"] == "NOPE-EN001"
    assert sync.index.get(f"{shown}.jpg")["source"] == "yugipedia"


def test_several_yugipedia_artworks_leave_the_default_art(folder, monkeypatch):  # #628
    monkeypatch.setitem(ALLIMAGES, "DarkMagician-NOPE-EN-", _nope_files("", "-AA"))
    _, report = run_sync(folder, {"en": [DM_UNLISTED]}, FakeHttp(), dry_run=False)
    assert image_sync.display_image_id(46986414, "NOPE-EN001", "Common", 46986414, index_path=folder.index) == 46986414
    assert report["printings"]["unmatched"] == 1 and report["printings"]["yugipedia_fallback"] == 0


@pytest.mark.parametrize("failure", ["raises", "503"])
def test_an_unreachable_yugipedia_is_asked_once_and_the_run_goes_on(folder, failure):  # #628
    class Down(FakeHttp):
        asked = 0

        async def get(self, url, params=None, max_bytes=image_sync.MAX_IMAGE_BYTES):
            if url == image_sync.YUGIPEDIA_API:
                Down.asked += 1
                if failure == "raises":
                    raise TimeoutError("unreachable")
                return image_sync.HttpResponse(503, b"", {})
            return await super().get(url, params, max_bytes=max_bytes)

    two = card(46986414, "Dark Magician", ygo_images(46986414, 46986415),
               [printing("NOPE-EN001", "Common", 46986414, "(C)"), printing("NOPE-EN002", "Common", 46986414, "(C)")])
    sync, report = run_sync(folder, {"en": [two]}, Down(), dry_run=False)
    assert Down.asked == (1 if failure == "raises" else 1 + sync.fetcher.retries)
    assert report["printings"]["unmatched"] == 2 and (folder.images / "46986414.jpg").exists()


def test_looking_up_tells_how_far_it_is(folder):
    told = []
    sync = ImageSync(no_sleep_fetcher(FakeHttp()), index=SourceIndex(folder.index), images_dir=str(folder.images),
                     manifest_path=folder.manifest)
    asyncio.run(sync.run(build_plan({"en": [DMG, TELEPORT]}, {}), SyncOptions(dry_run=True), told.append))
    total = told[-1]["total"]
    assert total > 0 and [one["done"] for one in told] == list(range(total + 1))
    assert {one["step"] for one in told} == {"Looking up"}


def test_a_site_that_does_not_answer_is_named(folder):
    class Slow(FakeHttp):
        async def get(self, url, params=None, max_bytes=None):
            await asyncio.sleep(0.2)
            return await super().get(url, params, max_bytes)

    told = []
    fetcher = no_sleep_fetcher(Slow(), slow_after=0.05)
    fetcher.on_slow = told.append
    asyncio.run(fetcher.get(art_sources.YGORESOURCES_MANIFEST, max_bytes=art_sources.MANIFEST_MAX_BYTES))
    assert told == ["YGOResources", None]


def test_stop_does_not_wait_for_a_site_that_does_not_answer(folder):
    class Silent(FakeHttp):
        async def get(self, url, params=None, max_bytes=None):
            await asyncio.sleep(60)

    fetcher = no_sleep_fetcher(Silent(), slow_after=0.01)
    fetcher.on_slow, fetcher.stopped = (lambda site: None), (lambda: True)
    with pytest.raises(image_sync.Stopped):
        asyncio.run(asyncio.wait_for(fetcher.get(art_sources.YGORESOURCES_MANIFEST), 5))
