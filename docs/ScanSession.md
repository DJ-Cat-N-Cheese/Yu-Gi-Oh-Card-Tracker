# Scan session and Review (web app)

Server side of the new scan and review pages. The older pages are described in `CardScanning.md`.

**The rule:** a wrong card is never saved silently, and a scanned one is never lost or counted twice. A question is better.

| Module | Does |
|---|---|
| `src/services/scan_core.py` | The only place that knows the scanner core. The core decides what a picture shows and whether it is a new card |
| `src/services/scan_session.py` | Pictures, cards, settings, undo. One file `data/scans/session.json`, pictures in `data/scan_frames/` (private, not in a backup) |
| `src/services/scan_printings.py` | The printings an unclear card can be |
| `src/services/review_desk.py` | Questions and answers. A question is a card of the session in the state `needs_review` |
| `src/services/scan_saving.py` | Saving through `operations`: collection, list and undo as one step. The scans of the cards go to `card_scans` afterwards |
| `src/services/scanning.py` | The instances of this installation, and the switch `OLDER_PAGES_ARE_GONE` |

## Life of a card
`reading` (better pictures may follow) -> `ready` or `needs_review` -> `ready` (answered) -> `saved`, or `removed`.

- A card is `ready` only if card, set code, rarity, artwork, language and edition are all certain. The default language is only shown first in a question. Rarity and edition have no default and are never preselected.
- The owner can say `same_for_all`: "1st Edition" or a language for all cards of this list. It is off at the start, a chip on the page, and off again when the list is saved or cleared. It fills only what the scanner could not read. If the picture shows something else, the card becomes a question.
- Its `id` stays the same all the way and is the `source_ref` for the ledger. Each physical card has its own.
- What a person changed, answered or removed is not changed by later pictures.
- An answer has to say every part in `open`; otherwise `422 <part>_needed`.

## Life of a picture
Accepted = written to disk. It is deleted only after its result is stored. If reading fails it is tried again after newer pictures, at most three times, then it is `unread`: try again, ask in Review, or discard. While the scanner does not work, pictures wait. After a restart they are read.

## Saving
`POST /scan/session/commit` needs `src/services/operations.py`; without it the answer is `503 saving_not_ready` and the cards stay. `503 operation_pending`: the save finishes by itself, its cards are locked (`being_saved`) until then. The undo of a save goes through the operation and brings the cards back to the list.

## Events (`/api/v1/live`)
Topic `scan`: `session.changed`, `capture.queued`, `capture.done`, `capture.failed`, `item.changed`, `item.removed`, `engine.changed`, `camera.changed`. Topic `review`: `review.changed` with `pending` and `skipped`. Events carry ids and counts, never pictures.
