"""A stop or a full disk at every step leaves a deck and the decision about it both as before, or both changed."""

import os
import subprocess
import sys

import pytest

from src.core.models import Deck
from src.services.deck_proposals import DeckProposals
from tests import deck_steps


@pytest.mark.skipif(not hasattr(os, "fork"), reason="needs fork")
def test_nothing_is_left_half_done(tmp_path):
    os.mkdir(tmp_path / "disk")
    done = subprocess.run([sys.executable, deck_steps.__file__, str(tmp_path), "kill"], capture_output=True, text=True, timeout=600)
    assert done.returncode == 0 and "no complaints" in done.stdout, done.stdout[-3000:] + done.stderr[-3000:]
    done = subprocess.run([sys.executable, "-c", (
        "import sys; from tests.deck_steps import main; sys.exit(main(sys.argv[1], ['full', 'once'], 5))"), str(tmp_path / "disk")],
        capture_output=True, text=True, timeout=600, cwd=tmp_path, env={**os.environ, "PYTHONPATH": deck_steps.ROOT})
    assert done.returncode == 0, done.stdout[-3000:] + done.stderr[-3000:]


def test_a_stop_is_finished_at_the_next_start_also_inside_another_event(tmp_path, monkeypatch):
    deck_steps.prepare(str(tmp_path))
    app = deck_steps.App(str(tmp_path))
    with monkeypatch.context() as patch:
        patch.setattr(app.proposals, "_finish", lambda *_: (_ for _ in ()).throw(KeyboardInterrupt))
        with pytest.raises(KeyboardInterrupt):
            deck_steps.ACTIONS["make"](app)
    again = deck_steps.App(str(tmp_path))
    assert again.state()["proposals"] == [["Wave", "applied", "Wave.ydk"]] and again.state()["one_event"] == 1
    again.library.persistence.save_deck(Deck(main=[1]), "Wave.ydk", force=True)
    assert "changed" in DeckProposals(again.library).undo_problem(again.proposals.all()[0])


@pytest.fixture(autouse=True)
def _own_history():
    yield
    deck_steps.audit.set_directory(None)
