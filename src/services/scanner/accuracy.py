"""How often an automatic accept was corrected by the user. Counted on this computer, sent nowhere."""
import json
import os
import tempfile
from typing import Any, Dict

from src.core.file_locks import lock_for

_KEEP_IDS = 5000


class AcceptAccuracy:
    """Numbers and scan IDs only: no names, codes, pictures or times.

    Not part of the audit history, which records the correction itself.
    """

    def __init__(self, path: str = "data/scan_accuracy.json"):
        self.path = path

    def _load(self) -> Dict[str, Any]:
        try:
            with open(self.path, encoding="utf-8") as file:
                data = json.load(file)
            return dict(accepted=int(data["accepted"]), corrected=int(data["corrected"]),
                        fields={str(k): int(v) for k, v in data["fields"].items()},
                        open=[str(i) for i in data["open"]], wrong={str(k): list(v) for k, v in data["wrong"].items()})
        except FileNotFoundError:
            return dict(accepted=0, corrected=0, fields={}, open=[], wrong={})

    def _change(self, change) -> None:
        with lock_for(self.path):
            data = self._load()
            if not change(data):
                return
            data["open"] = data["open"][-_KEEP_IDS:]
            data["wrong"] = dict(list(data["wrong"].items())[-_KEEP_IDS:])
            folder = os.path.dirname(os.path.abspath(self.path))
            os.makedirs(folder, exist_ok=True)
            handle, part = tempfile.mkstemp(dir=folder, suffix=".tmp")
            try:
                with os.fdopen(handle, "w", encoding="utf-8") as file:
                    json.dump(data, file)
                os.replace(part, self.path)
            except BaseException:
                os.unlink(part)
                raise

    def accepted(self, item_id: str) -> None:
        """A card was saved without a question. Saying it twice counts once."""
        def change(data):
            if item_id in data["open"]:
                return False
            data["open"].append(item_id)
            data["accepted"] += 1
            return True
        self._change(change)

    def corrected(self, item_id: str, field: str) -> None:
        """The user changed ``field`` of a card accepted automatically. One wrong card, however many fields."""
        def change(data):
            known = data["wrong"].get(item_id, [])
            if item_id not in data["open"] or field in known:
                return False
            data["corrected"] += not known
            data["wrong"][item_id] = [*known, field]
            data["fields"][field] = data["fields"].get(field, 0) + 1
            return True
        self._change(change)

    def summary(self) -> Dict[str, Any]:
        """``at_most``: the true share of wrong accepts is below this with 95 % certainty; None without any accept."""
        with lock_for(self.path):
            data = self._load()
        return dict(accepted=data["accepted"], corrected=data["corrected"], fields=data["fields"],
                    at_most=upper_bound(data["corrected"], data["accepted"]))


def upper_bound(wrong: int, total: int, confidence: float = .95):
    """Exact (Clopper-Pearson) one-sided bound, by halving."""
    if total <= 0:
        return None
    if wrong >= total:
        return 1.
    low, high = wrong / total, 1.
    for _ in range(50):
        share = (low + high) / 2
        term = below = (1 - share) ** total
        for k in range(1, wrong + 1):
            term *= (total - k + 1) / k * share / (1 - share)
            below += term
        low, high = (share, high) if below > 1 - confidence else (low, share)
    return round(high, 4)
