"""The files of one part of the tests, for GitHub, where the parts run side by side: ``python tests/parts.py 1 3``.

Every file is in exactly one part (tests/test_parts.py). A new file needs no entry here: it counts by its size.
"""

import re
import sys
from pathlib import Path
from typing import Dict, List

TESTS = Path(__file__).resolve().parent
# Seconds on GitHub, only of the slow files and only to give every part about the same time.
SECONDS: Dict[str, float] = {
    "test_web_server_process.py": 91, "test_operations.py": 83, "test_price_imports.py": 63, "test_api_merge.py": 40,
    "test_scan_session_api.py": 38, "test_collection_changes.py": 36, "test_web_security.py": 30,
    "test_web_idempotency.py": 28, "test_web_app.py": 27, "test_pictures_api.py": 24, "test_web_live.py": 24,
    "test_mcp_server.py": 21, "test_deck_summary.py": 19, "test_deck_undo.py": 19, "test_app_data_api.py": 19,
    "test_card_scan_links.py": 19, "test_collection_processes.py": 19, "test_backup_restore.py": 18,
    "test_web_sessions.py": 16, "test_deck_files_safe.py": 14, "test_recovery_api.py": 14,
    "test_ledger_random.py": 13, "test_price_thinning.py": 13, "test_history_events.py": 12,
    "test_mcp_evening.py": 12, "test_catalog_auto.py": 11, "test_catalog_repair_ledger.py": 10,
    "test_deck_steps.py": 10, "test_deck_suggestions.py": 10, "test_scan_lab.py": 10, "test_catalog_repair.py": 10,
}
BYTES_PER_SECOND = 12_000
OLD_PAGES = re.compile(r"nicegui|src\.ui|src/ui|page_env")


def files() -> List[str]:
    """What ``pytest tests/`` finds, in its order."""
    return sorted({path.relative_to(TESTS).as_posix() for pattern in ("test_*.py", "*_test.py") for path in TESTS.rglob(pattern)})


def part(number: int, of: int) -> List[str]:
    """Part ``number`` (from 1): the slowest goes first, each to the part that has the least so far.

    The tests of the old pages stay together: some replace NiceGUI for everybody, and others rely on it."""
    if not 1 <= number <= of:
        raise ValueError(f"there is no part {number} of {of}")
    seconds = {name: SECONDS.get(name, (TESTS / name).stat().st_size / BYTES_PER_SECOND) for name in files()}
    together = [name for name in seconds if OLD_PAGES.search((TESTS / name).read_text(encoding="utf-8"))]
    groups = [[name] for name in seconds if name not in together] + ([together] if together else [])
    parts, sums = [[] for _ in range(of)], [0.0] * of
    for group in sorted(groups, key=lambda group: (-sum(seconds[name] for name in group), group)):
        least = sums.index(min(sums))
        parts[least] += group
        sums[least] += sum(seconds[name] for name in group)
    return sorted(parts[number - 1])


if __name__ == "__main__":
    print("\n".join(f"tests/{name}" for name in part(int(sys.argv[1]), int(sys.argv[2]))))
