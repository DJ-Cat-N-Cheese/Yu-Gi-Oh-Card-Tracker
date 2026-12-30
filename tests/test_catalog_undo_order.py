"""Changes of a few sets, at random, taken back in any order: each time either it is refused, or exactly this change is
gone and everything newer is as it was."""

import random
import re

import pytest

from src.services.catalog_edits import EditRefused
from tests.test_catalog_auto import env  # noqa: F401 (fixtures)
from tests.test_catalog_base import _view, run
from tests.test_catalog_edits import hand  # noqa: F401 (fixtures)


def _step(hand, rng):  # noqa: F811
    """One change that fits the cards as they are now."""
    service, view = hand.service, _view(hand.service)
    printings = [(cid, s) for cid, card in view.items() for s in card["card_sets"]]
    if not printings:
        return None
    sets = sorted({(s["set_code"].split("-")[0], s["set_name"]) for _, s in printings})
    (prefix, name), (cid, printing) = rng.choice(sets), rng.choice(printings)
    other, new, number = rng.choice(["ALP", "BET", "AAA", "BBB"]), f"N{rng.randrange(1000)}", rng.randrange(100, 999)
    return rng.choice([
        lambda: service.bulk_update_set_prefix(prefix, other),
        lambda: service.bulk_delete_set(prefix),
        lambda: service.edit_set(prefix, name, {"name": new}),
        lambda: service.add_card_variant(1, name, f"{prefix}-EN{number}", "Common", image_id=1),
        lambda: service.update_card_variant(cid, printing["variant_id"], printing["set_code"], new, printing["image_id"]),
        lambda: service.delete_card_variant(cid, printing["variant_id"]),
        lambda: service.update_card_fields(cid, {"desc": rng.choice(["One", "Two"])}),
        lambda: service.bulk_add_rarity_to_set(prefix, "Secret Rare"),
    ])


def _own(service):
    """The own changes, one value each, and the set rules."""
    doc = service.overlay.language("en")
    parts = {}
    for cid, entry in (doc.get("cards") or {}).items():
        for name, value in entry.items():
            if name in ("fields", "variants"):
                parts.update({(cid, name, key): item for key, item in value.items()})
            else:
                parts[cid, name] = value
    return parts, list(doc.get("set_rules") or [])


def _shown(service):
    found = {}
    for cid, card in _view(service).items():
        found[cid, "desc"] = card["desc"]
        for s in card["card_sets"]:
            found.update({(cid, s["variant_id"], key): s[key] for key in ("set_code", "set_name", "set_rarity")})
    return found


def _diff(before, after):
    return {key: after.get(key) for key in {*before, *after} if before.get(key) != after.get(key)}


@pytest.mark.parametrize("seed", range(40))
def test_any_order(hand, seed):  # noqa: F811
    rng, done = random.Random(seed), []
    for at in range(rng.randrange(3, 9)):
        work = _step(hand, rng)
        if work is None:
            break
        before, shown = _own(hand.service), _shown(hand.service)
        try:
            coroutine = work()
            _, edit = run(hand.edits.change("en", f"change {at}", lambda: coroutine))
        except (ValueError, LookupError):
            continue
        if edit:
            done.append({"at": at, "id": edit, "before": before[0], "touched": set(_diff(before[0], _own(hand.service)[0])),
                         "rules": [r for r in _own(hand.service)[1] if r not in before[1]], "shown": _diff(shown, _shown(hand.service))})
    standing = list(done)
    while standing:
        for change in rng.sample(standing, len(standing)):
            (parts, rules), shown = _own(hand.service), _shown(hand.service)
            try:
                run(hand.edits.undo(change["id"]))
            except EditRefused as refused:
                assert (_own(hand.service), _shown(hand.service)) == ((parts, rules), shown)
                if "cannot be taken back any more" not in str(refused):  # what it removed stays removed
                    continue
                standing.remove(change)
                break
            standing.remove(change)
            now, what = _own(hand.service), f"seed {seed}: change {change['at']} of {[c['at'] for c in done]} undone"
            newer = [c for c in standing if c["at"] > change["at"]]
            assert set(_diff(parts, now[0])) <= change["touched"], what
            assert not set(_diff(parts, now[0])) & {key for c in newer for key in c["touched"]}, what
            gone = {key for c in newer for key in c["touched"] if key not in now[0]}  # removed since: stays removed
            assert {key: now[0].get(key) for key in change["touched"] - gone} == {key: change["before"].get(key) for key in change["touched"] - gone}, what
            assert now[1] == [r for r in rules if r not in change["rules"]], what
            lost = {key for c in newer for key, value in c["shown"].items() if shown.get(key) == value != _shown(hand.service).get(key)
                    and (value is not None or key[1] != "desc")}  # a card without any printing is not shown at all
            assert not lost, (what, [(c["at"], {k: c["shown"][k] for k in lost if k in c["shown"]}, k_) for c in newer for k_ in [0]], {k: (shown.get(k), _shown(hand.service).get(k)) for k in lost}, change["at"], change["shown"])
            break
        else:
            said = []
            for change in standing:
                try:
                    run(hand.edits.undo(change["id"]))
                except EditRefused as refused:
                    said.append(str(refused))
            pytest.fail(f"seed {seed}: none of {[c['at'] for c in standing]} can be taken back: {said}")


@pytest.mark.parametrize("seed", range(20))
def test_every_set_change_can_still_be_taken_back_after_many_changes_of_cards(hand, seed):  # noqa: F811
    """The changes of single cards have no Undo any more then. Whatever is named as being in the way is a set that the
    list still offers, or a printing that the page of its card gives up."""
    rng = random.Random(seed)

    def change(work, what):
        try:
            coroutine = work()
            run(hand.edits.change("en", what, lambda: coroutine))
        except (ValueError, LookupError):
            pass

    for at in range(rng.randrange(4, 10)):
        work = _step(hand, rng)
        if work is None:
            break
        change(work, f"change {at}")
    for number in range(52):
        change(lambda number=number: hand.service.update_card_fields(rng.choice([1, 2, 3]), {"desc": f"Note {number}"}), "note")

    for _ in range(100):
        lines = run(hand.edits.own("en"))["sets"]
        if not lines:
            return
        assert all(line["undo_id"] for line in lines), lines
        refusals = []
        for line in rng.sample(lines, len(lines)):
            try:
                run(hand.edits.undo(line["undo_id"]))
                break
            except EditRefused as refused:
                refusals.append(str(refused))
        else:
            on_page = [re.match(r"(.+) was changed since: (\S+)\. ", said) for said in refusals]
            assert any(on_page), f"seed {seed}: nothing to do about {refusals}"
            name, code = next(found for found in on_page if found).groups()
            cid = next(cid for cid, card in _view(hand.service).items() if card["name"] == name)
            variants = hand.service.overlay.language("en")["cards"][str(cid)]["variants"]
            for vid, op in list(variants.items()):
                if code in {(op.get(part) or {}).get("set_code") for part in ("data", "match")}:
                    run(hand.service.forget_card_edits(cid, "variants", variant_id=vid))
    pytest.fail(f"seed {seed}: still there {run(hand.edits.own('en'))['sets']}")
