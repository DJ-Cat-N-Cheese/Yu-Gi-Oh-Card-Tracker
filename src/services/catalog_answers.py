"""Answers to the questions of the card database, and the way back: the questions are open again and everything their
answer changed is as before.

``answers.json`` in the catalog store keeps the last ones. An undo is noted before it begins and marked as done after
everything else: if the app was stopped in between, :meth:`CatalogAnswers.resume` does the rest.
"""

from __future__ import annotations

import asyncio
import logging
import uuid
from typing import Any, Dict, Iterable, List, Mapping, Sequence

from src.core.file_locks import lock_for
from src.services.catalog_repair import RepairRefused
from src.services.offload import io_bound
from src.services.sources import Unreadable, iso, now, read_original, write_json

logger = logging.getLogger(__name__)
KEEP = 50


class AlreadyTakenBack(RepairRefused):
    pass


class CatalogAnswers:
    def __init__(self, updates: Any) -> None:
        self.updates = updates
        self._turn = asyncio.Lock()

    @property
    def store(self) -> Any:
        return self.updates.store

    @property
    def path(self) -> str:
        return self.store.path("answers")

    def _decided(self) -> Dict[str, Any]:
        return {key: value for key, value in self.store.review()["decided"].items() if value.get("decision") in ("applied", "dismissed")}

    def _keep(self, before: Mapping[str, Any], questions: Sequence[Mapping[str, Any]], **more: Any) -> Dict[str, Any]:
        """Notes what was decided since ``before``. ``questions`` were open then."""
        keys = [key for key, value in self._decided().items() if before.get(key) != value]
        gone = [q for q in questions if q["id"] in keys or q.get("group") in keys]
        if not keys:
            return {"undo_id": None, "answered": 0}
        record = {"id": f"ca-{uuid.uuid4().hex}", "at": iso(now()), "keys": keys, "questions": gone, **more}
        with lock_for(self.path):
            write_json(self.path, [*(read_original(self.path, list) or []), record][-KEEP:])
        return {"undo_id": record["id"], "answered": len({q.get("group") or q["id"] for q in gone})}

    # answers -------------------------------------------------------------------------

    async def about_updates(self, answers: Iterable[Any]) -> Dict[str, Any]:
        """``answers``: each with ``id``, ``decision`` (accept or dismiss) and ``image_ids``."""
        answers = list(answers)
        accept = [a for a in answers if a.decision == "accept"]
        async with self._turn:
            open_ = (await io_bound(self.store.review))["items"]
            done_before = [u["id"] for u in await io_bound(self.updates.updates)]
            before, parts = await io_bound(self._decided), []  # type: Dict[str, Any], List[Dict[str, Any]]
            try:
                done = await self.updates.accept([a.id for a in accept], {a.id: a.image_ids for a in accept}, parts)
                gone = await io_bound(self.store.decide, [a.id for a in answers if a.decision == "dismiss"], "dismissed", iso(now()))
            finally:  # also what was done before an error can be taken back
                kept = await io_bound(lambda: self._keep(before, open_, about="updates", parts=parts, updates=done_before))
        run_again = done.pop("run_again", False) or any(item["kind"] == "renumbered" for item in gone)
        return {**done, **kept, "dismissed": len({item["group"] for item in gone}), "run_again": run_again}

    async def about_repair(self, answers: Iterable[Mapping[str, Any]]) -> Dict[str, Any]:
        async with self._turn:
            open_ = (await io_bound(self.updates.repair.state)).get("questions") or []
            before = await io_bound(self._decided)
            try:
                done = await self.updates.repair.answer(answers)
            except (Unreadable, RepairRefused) as exc:
                if (await io_bound(lambda: self._keep(before, open_, about="repair")))["answered"]:
                    raise type(exc)(f"Your answer is saved, but the correction could not be made: {exc}") from exc
                raise
            repair = done.pop("repair", None)
            kept = await io_bound(lambda: self._keep(before, open_, about="repair", repair=repair))
        return {**done, "undo_id": kept["undo_id"]}

    # the way back --------------------------------------------------------------------

    def _record(self, answer_id: str) -> Dict[str, Any]:
        found = next((r for r in read_original(self.path, list) or [] if r["id"] == answer_id), None)
        if found is None:
            raise LookupError("This answer is not known any more")
        return found

    async def undo(self, answer_id: str) -> Dict[str, Any]:
        """``kept``: cards that were changed since and stay as they are."""
        async with self._turn:
            record = await io_bound(self._record, answer_id)
            if record.get("undone"):
                raise AlreadyTakenBack("This answer is already taken back")
            if not record.get("begun"):
                await io_bound(self._still_possible, record)
                await io_bound(self._note, answer_id, "begun")
            return {"id": answer_id, "kept": await self._take_back(record)}

    async def resume(self) -> None:
        """Ends an undo that a stop of the app interrupted."""
        def waiting() -> List[Dict[str, Any]]:
            return [r for r in read_original(self.path, list) or [] if r.get("begun") and not r.get("undone")]

        if self._turn.locked() or not await io_bound(waiting):
            return
        async with self._turn:
            for record in await io_bound(waiting):
                try:
                    await self._take_back(record)
                except Exception:  # the page still opens, and the next look tries again
                    logger.exception("An answer could not be taken back completely")

    async def _take_back(self, record: Mapping[str, Any]) -> int:
        kept = await (self._undo_repair(record) if record["about"] == "repair" else self._undo_updates(record))
        await io_bound(self._ask_again, record)
        return kept

    def _note(self, answer_id: str, what: str) -> None:
        with lock_for(self.path):
            write_json(self.path, [{**r, what: iso(now())} if r["id"] == answer_id else r for r in read_original(self.path, list) or []])

    def _still_possible(self, record: Mapping[str, Any]) -> None:
        """An answer that the next run carries out can only go back before that run."""
        if record["about"] == "repair":
            if record.get("repair"):
                return
            keys = {key for key, value in self._decided().items() if key in set(record["keys"]) and value["decision"] == "applied"}
            if keys and any(c["id"] in keys for r in self.updates.repair._records() if r["state"] == "done" for c in r["changes"]):
                raise RepairRefused("the entries are corrected already; undo that correction instead")
        elif any(q["kind"] in ("many_changes", "renumbered") for q in record["questions"]) and any(
                u["id"] not in record["updates"] and not u.get("undone") for u in self.updates.updates()):
            raise RepairRefused("the next update has used this answer already; undo that update instead")

    async def _undo_repair(self, record: Mapping[str, Any]) -> int:
        if not record.get("repair"):
            return 0
        repair = self.updates.repair
        if (await io_bound(repair.record, record["repair"]))["state"] == "undone":
            return 0  # by an undo that was interrupted, or on the page of the corrections
        return len((await repair.undo(record["repair"]))["kept"])

    async def _undo_updates(self, record: Mapping[str, Any]) -> int:
        kept = set()
        for part in reversed(record["parts"]):
            service = self.updates.service
            entries = (await io_bound(service.overlay.language, part["language"])).get("cards") or {}
            if all(entries.get(cid) == before for cid, before in part["overlay_before"].items()):
                continue  # done already
            kept.update((await service.undo_reviewed_update(part, language=part["language"]))["kept"])
        return len(kept)

    def _ask_again(self, record: Mapping[str, Any]) -> None:
        repair = record["about"] == "repair"
        self.store.take_back(record["keys"], [] if repair else record["questions"])
        if repair:
            self.updates.repair.ask_again(record["questions"])
        self._note(record["id"], "undone")


