"""The parts in which GitHub runs the tests: no test is left out, none runs twice."""

import re
from collections import Counter
from pathlib import Path

import pytest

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


def test_the_workflows_run_every_part():
    """``matrix`` counts from 1 to the number that the command divides by."""
    for name, divides in (("tests.yml", r"tests/parts\.py \$\{\{ matrix\.part \}\} (\d+)"), ("web.yml", r"--shard=\$\{\{ matrix\.part \}\}/(\d+)")):
        text = (WORKFLOWS / name).read_text(encoding="utf-8")
        listed = [int(number) for number in re.search(r"^ +part: \[([\d, ]+)\]$", text, re.M).group(1).split(",")]
        assert [int(number) for number in re.findall(divides, text)] == [len(listed)] and listed == list(range(1, len(listed) + 1))


def test_actions_are_pinned_by_commit():
    """A tag can be moved to other code, a commit cannot."""
    used = [line.strip() for path in WORKFLOWS.glob("*.yml") for line in path.read_text(encoding="utf-8").splitlines() if "uses:" in line]
    assert used and [line for line in used if not re.fullmatch(r"(- )?uses: [\w./-]+@[0-9a-f]{40}  # v\d+\.\d+\.\d+", line)] == []
