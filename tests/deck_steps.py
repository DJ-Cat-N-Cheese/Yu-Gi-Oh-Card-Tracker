"""Stops applying and undoing a suggestion or a proposed deck at every single step, in real processes. Started by
``test_deck_steps.py``; also by hand: ``python tests/deck_steps.py <empty folder> [kill|full|once] [each so many-th step]``.

``operation_steps`` has the machinery: every try works on a fresh copy in a child that is killed or whose disk is full,
then a second child starts like the app after a crash and looks what is there.
"""

import os
import shutil
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

from src.core.audit import audit  # noqa: E402
from src.core.models import ApiCard, Deck  # noqa: E402
from src.core.persistence import PersistenceManager  # noqa: E402
from src.services.deck_library import DeckLibraryService  # noqa: E402
from src.services.deck_proposals import DeckProposals  # noqa: E402
from src.services.deck_suggestions import DeckChange, DeckSuggestions  # noqa: E402
from src.services.deck_summary import catalog_of  # noqa: E402
from tests.operation_steps import child, good, trouble  # noqa: E402

CATALOG = catalog_of(ApiCard(id=number, name=f"Card {number}", type="Normal Monster", frameType="normal", desc="") for number in (1, 2, 3))


class App:
    def __init__(self, data):
        audit.set_directory(os.path.join(data, "audit"))
        audit.recover()
        self.data = data
        files = PersistenceManager(data_dir=os.path.join(data, "collections"), decks_dir=os.path.join(data, "decks"))
        self.library = DeckLibraryService(files)
        self.suggestions, self.proposals = DeckSuggestions(self.library), DeckProposals(self.library)
        self.suggestions.finish_all()
        self.proposals.finish_all()

    def state(self):
        """Everything that must agree, without ids and times."""
        entries = audit.query(limit=500)["items"]
        decks = {entry.key: self.library.persistence.load_deck(entry.filename, entry.folder) for entry in self.library.list_deck_entries()}
        return {
            "decks": {key: [deck.main, deck.side] for key, deck in decks.items()},
            "suggestions": sorted([one.reason, one.state, one.revision == decks["main/Tide.ydk"]._revision]
                                  for one in self.suggestions.of("main", "Tide.ydk")[1]),
            "proposals": [[one.name, one.state, one.filename] for one in self.proposals.all()],
            "history": sorted(entry["summary"].split(" (")[0].partition(": ")[0].replace("Imported", "Saved") for entry in entries),
            "one_event": len({entry["correlation_id"] for entry in entries[:2]}),
        }

    def leftovers(self):
        return [name for name in os.listdir(os.path.join(self.data, "decks")) if name.endswith(".tmp") or "damaged" in name]


def prepare(data):
    app = App(data)
    app.library.add_deck(Deck(main=[1, 1, 2], side=[2]), "Tide")
    app.library.update_details("Tide.ydk", "main", {"notes": "mine"})
    app.suggestions.add("main", "Tide.ydk", "", [
        ("first", [DeckChange(card_id=2, from_section="side", to_section="main"), DeckChange(card_id=1, from_section="main")]),
        ("second", [DeckChange(card_id=3, to_section="main")])], CATALOG)
    app.proposals.add("Wave", "", "New", {"main": [1, 2, 3]}, CATALOG)


def _first(app):
    return next(one for one in app.suggestions.of("main", "Tide.ydk")[1] if one.reason == "first")


ACTIONS = {
    "apply": lambda app: app.suggestions.apply("main", "Tide.ydk", _first(app).id, app.suggestions.of("main", "Tide.ydk")[0]._revision, False, CATALOG),
    "undo": lambda app: app.suggestions.undo("main", "Tide.ydk", _first(app).id),
    "make": lambda app: app.proposals.apply(app.proposals.all()[0].id, "Wave.ydk", "main"),
    "unmake": lambda app: app.proposals.undo(app.proposals.all()[0].id),
}


def attempt(kind, step, data, action, before, after):
    """One try. Whether trouble came at all, and what was wrong afterwards."""
    def struck():
        app = App(data)
        stop = trouble(kind, step)
        try:
            action(app)
            answer = "saved"
        except (OSError, ValueError) as exc:
            answer = f"refused: {type(exc).__name__}"
        steps = stop()
        audit.recover()  # the disk has room again: what the history could not write is written
        return [answer, steps, app.state() if kind != "kill" else None]

    first = child(struck)
    answer, steps, there = good(first) if first is not None else ("killed", step, None)
    if steps < step:
        return False, None
    state, left = good(child(lambda: (lambda app: [app.state(), app.leftovers()])(App(data))))
    for name, found in (("at once", there), ("after the next start", state)):
        if found is None:
            continue
        if found not in (before, after):
            return True, f"{answer}, {name}: neither before nor after: {found}"
        if answer != "killed" and (answer == "saved") != (found == after):
            return True, f"{answer}, {name}: the state is the other one"
    # A killed process cannot tidy up its temporary file; nothing reads it.
    if left and answer != "killed":
        return True, f"{answer}: left behind {left}"
    return True, None


def main(folder, kinds, stride=1):
    prepared = os.path.join(folder, "apply")
    good(child(lambda: prepare(prepared)))
    problems = []
    for name, start in (("apply", prepared), ("undo", None), ("make", prepared), ("unmake", None)):
        template = start or os.path.join(folder, name)
        done = os.path.join(folder, {"apply": "undo", "make": "unmake"}.get(name, f"after-{name}"))
        before = good(child(lambda: App(template).state()))
        shutil.copytree(template, done)
        after = good(child(lambda: (lambda app: (ACTIONS[name](app), app.state())[1])(App(done))))
        assert after != before and after["one_event"] == 1, after
        for kind in kinds:
            step, tried = 1, 0
            while True:
                data = os.path.join(folder, "try")
                shutil.copytree(template, data)
                came, problem = attempt(kind, step, data, ACTIONS[name], before, after)
                shutil.rmtree(data)
                if not came:
                    break
                tried += 1
                if problem:
                    problems.append(f"{name}, {kind} at step {step}: {problem}")
                step += stride if kind != "kill" else 1
            print(f"{name}, {kind}: {tried} stops")
            assert tried > 5
    print("\n".join(problems) or "no complaints")
    return 1 if problems else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1], sys.argv[2:3] or ["kill", "full", "once"], int(sys.argv[3]) if len(sys.argv) > 3 else 1))
