"""Undo entries that are written only once the change they describe is saved (#600).

Pages change their in-memory collection or deck first and save it later (often
debounced). Writing the undo/changelog entry at change time let "Undo Last"
revert a change that was never saved, for example after a save that was
refused because the file changed elsewhere. Pages log into a
:class:`PendingChangelog` instead; the save path takes the entries for a file
before it saves, writes them to the real changelog after a successful save and
puts them back if the save fails, so a refused save leaves no undo entry.

The changelog file format is unchanged: entries are written with the same
``log_change`` / ``log_batch_change`` calls as before.
"""

from __future__ import annotations

import threading
from typing import Any, Dict, List, Optional, Tuple

from src.core.changelog_manager import ChangelogManager

Entry = Tuple[str, str, tuple]  # (target file, method name, arguments)


class PendingChangelog:
    """Same logging interface as :class:`ChangelogManager`, but deferred."""

    def __init__(self, manager: ChangelogManager):
        self.manager = manager
        self._entries: List[Entry] = []
        self._lock = threading.Lock()

    # -- the ChangelogManager logging interface ---------------------------------
    def log_change(self, target: str, action_type: str, card_data: Dict[str, Any], quantity: int,
                   stacks: Optional[List[Dict[str, Any]]] = None) -> None:
        args = (action_type, card_data, quantity) + ((stacks,) if stacks else ())
        with self._lock:
            self._entries.append((target, "log_change", args))

    def log_batch_change(self, target: str, description: str, changes: List[Dict[str, Any]]) -> None:
        with self._lock:
            self._entries.append((target, "log_batch_change", (description, changes)))

    # -- used by the save path ---------------------------------------------------
    def has_pending(self, target: str) -> bool:
        with self._lock:
            return any(entry[0] == target for entry in self._entries)

    def take(self, target: str) -> List[Entry]:
        """Remove and return the entries for ``target`` (called right before a save)."""
        with self._lock:
            taken = [entry for entry in self._entries if entry[0] == target]
            self._entries = [entry for entry in self._entries if entry[0] != target]
        return taken

    def restore(self, entries: List[Entry]) -> None:
        """The save failed: keep the entries (in order, before newer ones) for the next save."""
        if entries:
            with self._lock:
                self._entries = list(entries) + self._entries

    def commit(self, entries: List[Entry]) -> None:
        """The save succeeded: write the entries to the changelog, oldest first."""
        for target, method, args in entries:
            getattr(self.manager, method)(target, *args)

    def discard(self, target: str) -> None:
        """Drop unsaved entries for ``target`` (the page's changes were thrown away)."""
        self.take(target)
