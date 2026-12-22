"""The parts in which GitHub runs the tests: no test is left out, none runs twice."""

import re
from collections import Counter
from itertools import product
from pathlib import Path

import pytest
import yaml

from tests import parts

WORKFLOWS = Path(__file__).resolve().parent.parent / ".github" / "workflows"


@pytest.mark.parametrize("of", [1, 2, 3, 4, 7])
def test_every_file_is_in_exactly_one_part(of):
    found = Counter(name for number in range(1, of + 1) for name in parts.part(number, of))
    assert found == Counter(parts.files()) and "test_parts.py" in found


def test_a_part_that_does_not_exist_is_refused():
    for number in (0, 4):
        with pytest.raises(ValueError):
            parts.part(number, 3)


def _workflow(name):
    text = (WORKFLOWS / name).read_text(encoding="utf-8")
    return text, yaml.safe_load(text)["jobs"]


def test_the_python_job_runs_every_part():
    text, jobs = _workflow("tests.yml")
    [of] = re.findall(r"tests/parts\.py \$\{\{ matrix\.part \}\} (\d+)", text)
    assert jobs["part"]["strategy"]["matrix"] == {"part": list(range(1, int(of) + 1))}


def test_the_browser_job_runs_every_part_of_every_browser_and_width():
    text, jobs = _workflow("web.yml")
    [(webkit, chromium)] = re.findall(r"--shard=\$\{\{ matrix\.part \}\}/\$\{\{ matrix\.browser == 'webkit' && (\d+) \|\| (\d+) \}\}", text)
    matrix = jobs["browser-part"]["strategy"]["matrix"]
    left_out = matrix.get("exclude", [])
    runs = [run for run in ({"browser": b, "width": w, "part": p} for b, w, p in product(matrix["browser"], matrix["width"], matrix["part"]))
            if not any(rule.items() <= run.items() for rule in left_out)]
    for browser, of in (("webkit", webkit), ("chromium", chromium)):
        for width in (390, 1440):
            assert [run["part"] for run in runs if (run["browser"], run["width"]) == (browser, width)] == list(range(1, int(of) + 1))


def test_actions_are_pinned_by_commit():
    """A tag can be moved to other code, a commit cannot."""
    used = [line.strip() for path in WORKFLOWS.glob("*.yml") for line in path.read_text(encoding="utf-8").splitlines() if "uses:" in line]
    assert used and [line for line in used if not re.fullmatch(r"(- )?uses: [\w./-]+@[0-9a-f]{40}  # v\d+\.\d+\.\d+", line)] == []
