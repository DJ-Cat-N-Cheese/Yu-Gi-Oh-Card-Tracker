import hashlib
import os
import json
import time
from itertools import count
import logging
from src.core import user_scope
from src.core.audit import audit
from typing import Dict, Any, Optional, List, Union

logger = logging.getLogger(__name__)

CHANGELOGS_DIR = os.path.join("data", "changelogs")

class ChangelogManager:
    # A process-wide sequence remains unique even when the wall clock has a
    # coarse resolution or is mocked. It intentionally does not inspect log
    # files before appending.
    _entry_ids = count(time.monotonic_ns())

    def __init__(self, data_dir: str = CHANGELOGS_DIR, entity_type: str = "collection"):
        self.data_dir = data_dir
        # Audit entity type of the files this changelog belongs to.
        self.entity_type = entity_type
        os.makedirs(self.data_dir, exist_ok=True)

    def _get_filepath(self, collection_name: str) -> str:
        # Sanitize name to avoid path traversal
        safe_name = os.path.basename(collection_name)
        # Distinct log file for each collection file
        return os.path.join(self.data_dir, f"{safe_name}.log")

    def log_change(self, collection_name: str, action_type: str, card_data: Dict[str, Any], quantity: int,
                   stacks: Optional[List[Dict[str, Any]]] = None):
        """
        Logs a single change to the collection's changelog.
        action_type: 'ADD', 'REMOVE' or 'EDIT' (same copies, other price, date or value)
        card_data: dict containing card identifiers and variant properties
        stacks: the changed stacks before and after, so undo restores them exactly
                (see ``src.services.undo_service.change_records``)
        """
        entry = {
            "action": action_type,
            "quantity": quantity,
            "card_data": card_data,
            "type": "single"
        }
        if stacks:
            entry["stacks"] = stacks
        return self._write_entry(collection_name, entry)

    def log_batch_change(self, collection_name: str, description: str, changes: List[Dict[str, Any]],
                         operation_id: Optional[str] = None, storages: Optional[List[Dict[str, Any]]] = None):
        """
        Logs a batch of changes as a single transaction.
        changes: List of dicts, each containing {'action':..., 'quantity':..., 'card_data':...}
        operation_id: the change is one part of this operation (``src.services.operations``),
                      which also changed other stores and is undone as a whole
        storages: storages it made, changed or removed (``src.services.undo_service.storage_changes``)
        """
        return self._write_entry(collection_name, {
            "action": "BATCH",
            "description": description,
            "changes": changes,
            "type": "batch",
            **({"operation_id": operation_id} if operation_id else {}),
            **({"storages": storages} if storages else {}),
        }, raise_errors=operation_id is not None)  # the operation tries again

    def _write_entry(self, collection_name: str, entry_data: Dict[str, Any], raise_errors: bool = False) -> int:
        """Append one line and return its id."""
        filepath = self._get_filepath(collection_name)
        timestamp_ns = time.time_ns()
        entry_data['id'] = next(self._entry_ids)
        entry_data['timestamp'] = timestamp_ns / 1_000_000_000
        correlation_id = audit.current_correlation_id()
        if correlation_id and entry_data.get('type') != 'undo':
            entry_data['correlation_id'] = correlation_id  # the same change in the history

        try:
            os.makedirs(self.data_dir, exist_ok=True)
            with open(filepath, 'ab') as f:
                # A line that a crash or a full disk cut off must not swallow this one.
                torn = f.tell() > 0 and not self._ends_with_newline(filepath)
                f.write(("\n" if torn else "").encode() + json.dumps(entry_data).encode("utf-8") + b"\n")
                f.flush()
                os.fsync(f.fileno())

            if entry_data.get('type') == 'batch':
                logger.info(f"Logged batch change for {collection_name}: {entry_data.get('description')}")
            else:
                logger.info(f"Logged change for {collection_name}: {entry_data.get('action')} {entry_data.get('quantity')}x")
        except Exception as e:
            logger.error(f"Failed to log change for {collection_name}: {e}")
            if raise_errors:
                raise
        return entry_data['id']

    def _deleted(self) -> List[str]:
        folder = os.path.join(self.data_dir, "deleted")
        return [os.path.join(folder, name) for name in sorted(os.listdir(folder))] if os.path.isdir(folder) else []

    def put_aside(self, collection_name: str, content: Any = None) -> None:
        """The collection was deleted: a new one of its name must not get its changes. ``content``: what it held."""
        path = self._get_filepath(collection_name)
        if os.path.exists(path):
            folder = os.path.join(self.data_dir, "deleted")
            os.makedirs(folder, exist_ok=True)
            os.replace(path, os.path.join(folder, f"{os.path.basename(collection_name)}.{_mark(content)}.{time.time_ns()}.log"))

    def follow_new_file(self, collection_name: str, content: Any) -> None:
        """A file of this name was made. If it holds what a deleted one of the name held, the deletion was undone and
        its changes are back; else it has none yet."""
        start = f"{os.path.basename(collection_name)}.{_mark(content)}."
        old = [path for path in self._deleted() if os.path.basename(path).startswith(start)] if content else []
        self.put_aside(collection_name)
        if old:
            os.replace(old[-1], self._get_filepath(collection_name))

    def was_deleted_with(self, operation_id: str) -> bool:
        """Whether a deleted collection holds the changes of this operation."""
        wanted = json.dumps(operation_id).encode()
        for path in self._deleted():
            with open(path, "rb") as handle:
                if any(wanted in line for line in handle):
                    return True
        return False

    @staticmethod
    def _ends_with_newline(filepath: str) -> bool:
        with open(filepath, 'rb') as f:
            f.seek(-1, os.SEEK_END)
            return f.read(1) == b"\n"

    def get_last_change(self, collection_name: str) -> Optional[Dict[str, Any]]:
        """Returns the last change that has not been undone, or None."""
        history = self.load_history(collection_name)
        if history:
            return history[-1]
        return None

    def load_raw_history(self, collection_name: str) -> List[Dict[str, Any]]:
        """Every line of the changelog, including undo markers (append-only)."""
        filepath = self._get_filepath(collection_name)
        if not os.path.exists(filepath):
            return []

        history = []
        try:
            with open(filepath, 'r', encoding='utf-8') as f:
                for line_num, line in enumerate(f, start=1):
                    stripped = line.strip()
                    if not stripped:
                        continue
                    try:
                        history.append(json.loads(stripped))
                    except json.JSONDecodeError as e:
                        logger.warning(
                            f"Skipping malformed changelog entry in {collection_name} line {line_num}: {e}"
                        )
        except Exception as e:
            logger.error(f"Error loading history for {collection_name}: {e}")

        return history

    def has_change(self, collection_name: str, undo_id: str) -> bool:
        """Whether the collection has this change, also if it was undone. Its number is never given twice, so a
        collection that took the name of another one does not have it. ``undo_id``: as in the answer to a change."""
        number = undo_id.rpartition("#")[2]
        return any(undo_id == entry.get('operation_id') or number == str(entry.get('id')) for entry in self.load_raw_history(collection_name))

    def last_changes(self, collection_name: str) -> Dict[str, Dict[Any, float]]:
        """When each card and each printing (by ``variant_id``) was changed last, without what was undone."""
        cards: Dict[Any, float] = {}
        printings: Dict[Any, float] = {}
        for entry in self.load_history(collection_name):
            at = entry.get('timestamp') or 0
            for change in entry.get('changes', []) if entry.get('type') == 'batch' else [entry]:
                data = change.get('card_data') or {}
                for times, name in ((cards, data.get('card_id')), (printings, data.get('variant_id'))):
                    if name is not None:
                        times[name] = max(times.get(name, 0), at)
        return {"cards": cards, "printings": printings}

    def added_since(self, collection_name: str, since: float) -> List[Dict[str, Any]]:
        """Copies that came in since then, per printing, the latest first. Moving, editing or another printing for the
        same card adds nothing, and what was removed again or undone does not count."""
        added: Dict[Any, Dict[str, Any]] = {}
        for entry in self.load_history(collection_name):
            at = entry.get('timestamp') or 0
            if at < since:
                continue
            nets: Dict[Any, Dict[Any, int]] = {}
            for change in entry.get('changes', []) if entry.get('type') == 'batch' else [entry]:
                data, sign = change.get('card_data') or {}, {'ADD': 1, 'REMOVE': -1}.get(change.get('action'), 0)
                if sign and data.get('card_id') is not None and data.get('variant_id') is not None:
                    card = nets.setdefault(data['card_id'], {})
                    card[data['variant_id']] = card.get(data['variant_id'], 0) + sign * int(change.get('quantity') or 0)
            for card_id, printings in nets.items():
                left = sum(printings.values())  # 0: the same copies, elsewhere or as another printing
                for variant_id, net in printings.items():
                    if net * left <= 0:
                        continue
                    count = max(-abs(left), min(abs(left), net))
                    left -= count
                    copies = added.get(variant_id, {}).get("copies", 0) + count
                    if copies <= 0:
                        added.pop(variant_id, None)
                    elif count > 0:
                        added.pop(variant_id, None)  # again at the end
                        added[variant_id] = {"card_id": card_id, "variant_id": variant_id, "copies": copies, "at": at}
                    else:
                        added[variant_id]["copies"] = copies
        return list(reversed(added.values()))

    def load_history(self, collection_name: str) -> List[Dict[str, Any]]:
        """The effective changes: every logged change that has not been undone.

        Undo never deletes a line; it appends an ``undo`` marker naming the
        undone entry's id, so the raw log keeps both.
        """
        effective: List[Dict[str, Any]] = []
        for entry in self.load_raw_history(collection_name):
            if entry.get('type') == 'undo':
                target = entry.get('undoes')
                for index in range(len(effective) - 1, -1, -1):
                    if effective[index].get('id') == target:
                        del effective[index]
                        break
                continue
            effective.append(entry)
        return effective

    def undo_last_change(self, collection_name: str, expected_id: Optional[int] = None) -> Optional[Dict[str, Any]]:
        """Mark the last effective change as undone and return it.

        With ``expected_id``, only if the last change still is that one; otherwise
        nothing is written and ``None`` is returned.

        Appends a compensating ``undo`` line (the original stays in the file)
        and records an ``undo`` entry in the audit history. The caller applies
        the inverse change and saves, which the audit log records as well.
        """
        history = self.load_history(collection_name)
        if not history:
            return None

        last_item = history[-1]
        if expected_id is not None and last_item.get('id') != expected_id:
            return None
        return self._mark_undone(collection_name, last_item)

    def undo_change(self, collection_name: str, change_id: int) -> Optional[Dict[str, Any]]:
        """Mark one change as undone, wherever it is in the history; ``None`` if it
        does not exist or was undone before."""
        change = next((c for c in self.load_history(collection_name) if c.get('id') == change_id), None)
        return self._mark_undone(collection_name, change) if change else None

    def _more_of(self, collection_name: str, change: Dict[str, Any]) -> bool:
        """Whether something else that was done together with ``change`` is not undone."""
        together = change.get('correlation_id')
        return bool(together) and any(c.get('correlation_id') == together for c in self.load_history(collection_name))

    def _mark_undone(self, collection_name: str, last_item: Dict[str, Any]) -> Optional[Dict[str, Any]]:
        marker = {
            "action": "UNDO",
            "type": "undo",
            "undoes": last_item.get('id'),
        }
        try:
            self._write_entry(collection_name, marker, raise_errors=True)
        except Exception as e:
            logger.error(f"Error recording undo for {collection_name}: {e}")
            return None

        audit.record(
            self.entity_type,
            os.path.basename(collection_name),
            "undo",
            before=last_item,
            after=_inverse_change(last_item),
            summary=f"Undid {_describe_change(last_item)} in {os.path.basename(collection_name)}",
            metadata={"undoes_changelog_id": last_item.get('id'), **({"part": True} if self._more_of(collection_name, last_item) else {})},
        )
        return last_item


def _mark(content: Any) -> str:
    return hashlib.sha256(json.dumps(content, sort_keys=True, default=str).encode("utf-8")).hexdigest()[:16] if content else "0" * 16


def _inverse_change(change: Dict[str, Any]) -> Dict[str, Any]:
    def _invert(single: Dict[str, Any]) -> Dict[str, Any]:
        action = single.get('action')
        inverse = {'ADD': 'REMOVE', 'REMOVE': 'ADD'}.get(action, action)
        return {"action": inverse, "quantity": single.get('quantity'), "card_data": single.get('card_data')}

    if change.get('type') == 'batch':
        return {"type": "batch", "changes": [_invert(c) for c in reversed(change.get('changes', []))]}
    return {"type": "single", **_invert(change)}


def _describe_change(change: Dict[str, Any]) -> str:
    if change.get('type') == 'batch':
        return f"batch '{change.get('description') or 'changes'}' ({len(change.get('changes', []))} changes)"
    card = change.get('card_data') or {}
    return f"{change.get('action')} {change.get('quantity')}x {card.get('name') or card.get('card_id')}"


def _changelogs_for(root: str) -> ChangelogManager:
    return ChangelogManager() if root == user_scope.DATA_ROOT else ChangelogManager(os.path.join(root, "changelogs"))


# Multi-user: the undo logs of every account in its own folder.
changelog_manager = user_scope.UserScoped(_changelogs_for)
