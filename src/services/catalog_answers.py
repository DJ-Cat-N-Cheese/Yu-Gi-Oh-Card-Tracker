"""Answers to the questions of the card database, and the way back: the questions are open again and everything their
answer changed is as before. An answer that comes while the catalog is being checked waits; the check that follows
carries out one after the other, each as a correction of its own.

``answers.json`` in the catalog store keeps the last ones. An answer is noted with its questions before its first write
and marked as done at the end. If the app was stopped in between, :meth:`CatalogAnswers.resume` takes a half answer
about an update back, so its questions are open again; one about existing entries is ended by the next check, or by the
same answer. An undo is noted before it begins, and ended there too.
"""

from __future__ import annotations

import asyncio
import logging
import uuid
from typing import Any, Dict, Iterable, List, Mapping, Sequence

from src.core.file_locks import lock_for
from src.services.catalog_auto import MANY
from src.services.catalog_repair import NOT_COUNTED, RepairRefused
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

    def _records(self) -> List[Dict[str, Any]]:
        return read_original(self.path, list) or []

    def _save(self, record: Mapping[str, Any]) -> None:
        with lock_for(self.path):
            others = [r for r in self._records() if r["id"] != record["id"]]
            write_json(self.path, [*others, record][-KEEP:])

    def _begin(self, about: str, questions: Sequence[Mapping[str, Any]], **more: Any) -> Dict[str, Any]:
        """Noted before the first write: whatever happens then, there is a way back."""
        decided = self.store.review()["decided"]
        keys = {q["id"] for q in questions} | {q["group"] for q in questions if q.get("group")}
        keys |= {f"{MANY}:{q['since']}" for q in questions if q.get("kind") == MANY}
        record = {"id": f"ca-{uuid.uuid4().hex}", "at": iso(now()), "about": about, "done": None, "questions": list(questions),
                  "decided_before": {key: decided.get(key) for key in keys}, **more}
        self._save(record)
        return record

    def _keys(self, record: Mapping[str, Any]) -> List[str]:
        """What this answer has decided."""
        decided = self.store.review()["decided"]
        return [key for key, before in record["decided_before"].items()
                if decided.get(key) != before and (decided.get(key) or {}).get("decision") in ("applied", "dismissed")]

    def _finish(self, record: Dict[str, Any]) -> Dict[str, Any]:
        keys = self._keys(record)
        gone = [q for q in record["questions"] if q["id"] in keys or q.get("group") in keys]
        if not (keys or record.get("parts")):  # nothing was done, so nothing can be taken back
            with lock_for(self.path):
                write_json(self.path, [r for r in self._records() if r["id"] != record["id"]])
            return {"undo_id": None, "answered": 0}
        self._save({**{k: v for k, v in record.items() if k != "entries_before"}, "keys": keys, "questions": gone, "done": iso(now())})
        return {"undo_id": record["id"], "answered": len({q.get("group") or q["id"] for q in gone})}

    # answers -------------------------------------------------------------------------

    async def about_updates(self, answers: Iterable[Any]) -> Dict[str, Any]:
        """``answers``: each with ``id``, ``decision`` (accept or dismiss) and ``image_ids``."""
        answers = list(answers)
        accept = [a for a in answers if a.decision == "accept"]
        async with self._turn:
            await self._tidy()
            open_ = (await io_bound(self.store.review))["items"]

            def named(some: Iterable[Any]) -> List[Dict[str, Any]]:
                ids = {a.id for a in some}
                return [q for q in open_ if q["id"] in ids or q["group"] in ids]

            record = await io_bound(lambda: self._begin(
                "updates", named(answers), parts=[], updates=[u["id"] for u in self.updates.updates()]))
            record["entries_before"] = await self._entries(named(accept))
            await io_bound(self._save, record)

            async def note(part: Dict[str, Any]) -> None:
                record["parts"].append(part)
                await io_bound(self._save, record)

            try:
                done = await self.updates.accept([a.id for a in accept], {a.id: a.image_ids for a in accept}, note)
                gone = await io_bound(self.store.decide, [a.id for a in answers if a.decision == "dismiss"], "dismissed", iso(now()))
            except Exception:  # not half of it
                await self._tidy()
                raise
            kept = await io_bound(self._finish, record)
        run_again = done.pop("run_again", False) or any(item["kind"] == "renumbered" for item in gone)
        return {**done, **kept, "dismissed": len({item["group"] for item in gone}), "run_again": run_again}

    async def about_repair(self, answers: Iterable[Mapping[str, Any]]) -> Dict[str, Any]:
        """``waiting``: saved, and corrected with the next check."""
        answers, repair = [dict(a) for a in answers], self.updates.repair
        async with self._turn:
            waiting = await self._carry_waiting()
            decisions, skipped, questions = await io_bound(repair.chosen, answers)
            # The same once more after the app was stopped: everything both do is one answer.
            before = next((r for r in reversed(await io_bound(self._records)) if r.get("answers") == answers and not r["done"]
                           and not r.get("undone")), None)
            if before is None and not decisions:
                return {"answered": 0, "corrected": 0, "skipped": skipped, "undo_id": None, "waiting": False}
            record = before or await io_bound(lambda: self._begin("repair", questions, answers=answers, decisions=decisions, repairs=[]))

            def note(repair_id: str) -> None:
                record["repairs"].append(repair_id)
                self._save(record)

            try:
                done = await repair.carry_out(record["decisions"], note, again=before is not None, without=waiting)
                record["waiting"] = done["waiting"]
            except (Unreadable, RepairRefused) as exc:
                if (await io_bound(self._finish, record))["answered"]:
                    raise type(exc)(f"Your answer is saved, but the correction could not be made: {exc}") from exc
                raise
            kept, skipped = await io_bound(self._finish, record), skipped + done.get("skipped", [])
        return {**kept, "corrected": done["corrected"], "waiting": done["waiting"], "skipped": skipped}

    async def carry_waiting(self) -> List[str]:
        """Corrects what was answered during a check, one answer after the other. Returns the decisions that go on waiting."""
        async with self._turn:
            return await self._carry_waiting()

    async def _carry_waiting(self) -> List[str]:
        left = [r for r in await io_bound(self._records) if r.get("waiting") and not r.get("undone") and not r.get("begun")]
        while left:
            record = left[0]
            later = [key for r in left[1:] for key in r["decisions"]]

            def note(repair_id: str) -> None:
                record["repairs"].append(repair_id)
                self._save(record)

            if (await self.updates.repair.carry_out(record["decisions"], note, again=True, without=later))["waiting"]:
                break
            record["waiting"] = False
            await io_bound(self._save, record)
            left.pop(0)
        return [key for r in left for key in r["decisions"]]

    async def _entries(self, questions: Sequence[Mapping[str, Any]]) -> Dict[str, Any]:
        """The cards that an answer may change, as they are now."""
        found: Dict[str, Any] = {}
        for language in sorted({q["language"] for q in questions if q["kind"] not in (MANY, "renumbered")}):
            ids = {q["card_id"] for q in questions if q["language"] == language}
            cards = await self.updates.service.load_card_database(language)
            entries = (await io_bound(self.updates.service.overlay.language, language)).get("cards") or {}
            found[language] = {"entries": {str(cid): entries.get(str(cid)) for cid in ids},
                               "cards": {str(c.id): c.model_dump(mode="json", by_alias=True, exclude_unset=True) for c in cards if c.id in ids}}
        return found

    async def _unnoted(self, record: Mapping[str, Any]) -> List[Dict[str, Any]]:
        """What was written when the app stopped before it could be noted."""
        found = []
        for language, before in (record.get("entries_before") or {}).items():
            known = dict(before["entries"])
            for part in record["parts"]:
                if part["language"] == language:
                    known.update(part["overlay_after"])
            entries = (await io_bound(self.updates.service.overlay.language, language)).get("cards") or {}
            ids = [cid for cid, entry in known.items() if entries.get(cid) != entry]
            if ids:
                found.append({"language": language, "summary": "an answer that was interrupted", "added_cards": [],
                              "cards_before": {cid: before["cards"][cid] for cid in ids if cid in before["cards"]},
                              "overlay_before": {cid: known[cid] for cid in ids}, "overlay_after": {cid: entries.get(cid) for cid in ids}})
        return found

    # the way back --------------------------------------------------------------------

    def _record(self, answer_id: str) -> Dict[str, Any]:
        found = next((r for r in self._records() if r["id"] == answer_id), None)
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
        """Ends what a stop of the app interrupted."""
        if not self._turn.locked() and await io_bound(self._interrupted):
            async with self._turn:
                await self._tidy()

    def _interrupted(self) -> List[Dict[str, Any]]:
        return [r for r in self._records() if not r.get("undone") and (r.get("begun") or r["about"] == "updates" and not r["done"])]

    async def _tidy(self) -> None:
        for record in reversed(await io_bound(self._interrupted)):
            try:
                if not record.get("begun"):  # half an answer
                    record = {**record, "keys": await io_bound(self._keys, record), "parts": [*record["parts"], *await self._unnoted(record)]}
                await self._take_back(record)
            except Exception:  # the page still opens, and the next look tries again
                logger.exception("An answer could not be taken back completely")

    async def _take_back(self, record: Mapping[str, Any]) -> int:
        kept = await (self._undo_repair(record) if record["about"] == "repair" else self._undo_updates(record))
        await io_bound(self._ask_again, record)
        return kept

    def _note(self, answer_id: str, what: str) -> None:
        with lock_for(self.path):
            write_json(self.path, [{**r, what: iso(now())} if r["id"] == answer_id else r for r in self._records()])

    def _still_possible(self, record: Mapping[str, Any]) -> None:
        """An answer that the next run carries out can only go back before that run."""
        if record["about"] == "repair":
            keys = set(record["keys"])
            for repair in self.updates.repair._records():
                ids = {c["id"] for c in repair["changes"] if c["kind"] not in NOT_COUNTED}
                if repair["state"] != "done" or repair["id"] in record["repairs"] or not ids & keys:
                    continue
                if ids - keys:
                    raise RepairRefused("The entries were corrected later, together with others. Undo that correction under What changed")
                record["repairs"].append(repair["id"])  # it was waiting, and nothing else was corrected with it
            self._save(record)
        elif any(q["kind"] in ("many_changes", "renumbered") for q in record["questions"]) and any(
                u["id"] not in record["updates"] and not u.get("undone") for u in self.updates.updates()):
            raise RepairRefused("the next update has used this answer already; undo that update instead")

    async def _undo_repair(self, record: Mapping[str, Any]) -> int:
        repair, kept = self.updates.repair, 0
        for repair_id in reversed(record["repairs"]):
            try:
                if (await io_bound(repair.record, repair_id))["state"] != "undone":  # by an interrupted undo, or on the page
                    kept += len((await repair.undo(repair_id))["kept"])
            except LookupError:  # it had nothing to correct
                continue
        return kept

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


