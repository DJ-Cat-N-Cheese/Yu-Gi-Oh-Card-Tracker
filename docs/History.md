# History (audit log)

OpenYuGi keeps an append-only history of every change to your data: who made it, through
which channel, what it looked like before and after, and which other changes belong to the
same operation. Entries are never edited or deleted. An undo is recorded as a new entry.

![History](images/history.jpg)

**History** shows which cards were added, removed, moved and changed, and changes of ban lists, each with **Undo** where
that is possible. Price updates, new sets, deck changes and settings come with **Show everything**; a line says how many
are hidden. Decks also have their own filter. **Full log** always has every entry, with search and filters.

## Where it is stored

- `data/audit/YYYY-MM.jsonl`: one JSON object per line, one file per UTC month.
- Each entry is appended with a single write under a file lock and then flushed to disk
  (`F_FULLFSYNC` on macOS), and concurrent writers (threads or processes) never mix their
  lines. A crash can leave at most one half-written last line; it is skipped when reading,
  and the next entry starts on a new line. A save and its history entry are not one atomic
  step: a crash between the two can lose that one entry.
- Every data file has a lock (`src/core/file_locks.py`) that is held from reading the old
  state through the write to the history entry, so entries are recorded in the order the
  writes happened and their before/after match the file. API card changes hold the
  collection's lock from load to save, so concurrent requests never lose an update.
- `data/audit/pending.jsonl`: if writing an entry fails (disk full, permissions), the change
  itself still succeeds and the entry goes to this spool. It is retried, in order and with
  its original timestamp, before the next entry, at startup and every 60 seconds in the background. While entries are waiting,
  every page shows a warning banner and `GET /api/v1/history/status` reports them.
- `data/audit/blobs/<id>.json.gz`: deletes and large bulk changes keep their complete
  before/after here (gzip, `sha256` in `metadata.blob`). The entry itself holds the
  summarized diff; `GET /api/v1/history/{id}/full` returns the full version, so a deleted
  collection of any size can be rebuilt.

## Entry format (`schema_version: 1`)

| Field | Meaning |
|---|---|
| `id` | Unique id, sortable in write order |
| `timestamp` | UTC, ISO 8601 with milliseconds (`...Z`) |
| `actor` | `{kind, name, key_id}`: `user`/`api_key`/`system`; the owner appears under the configured username (`local-user` only if none is known) |
| `source` | `ui`, `api`, `mcp`, `import`, `scan`, `system` or `legacy` (an operation label such as an import can override the channel) |
| `via` | The channel the actor used (`ui`, `api`, `system`, ...), kept even when `source` is an operation |
| `entity_type`, `entity_id` | What changed, see the table below |
| `action` | `create`, `update`, `delete`, `rename`, `move`, `import`, `undo`, `bulk_update`, ... |
| `before`, `after` | Only the parts that changed (`null` for create/delete sides) |
| `summary` | One readable line |
| `operation` | Label of the batch, for example `Yugipedia set import` |
| `reason` | Optional free text |
| `correlation_id` | Shared by every entry of one operation or save |
| `metadata` | Counts (`stats`), `quantity_delta`, truncation flags, ... |

New entries and collection operations use the same clock. If the computer clock goes back or two changes
fall in the same millisecond, the next change takes the following millisecond. This keeps moves and removals
after the scan they belong to, even across a restart or a month boundary. Older entries keep their timestamps.

Values under secret-looking keys (`password`, `*_hash`, `token`, `api_key`, `salt`,
`secret`, ...) are written as `[redacted]`, and key-shaped text (`oyk_...`, `Bearer ...`) is
redacted anywhere, including summaries, reasons and ids.

## What is recorded

| Entity type | Entity id | Recorded by |
|---|---|---|
| `collection` | `main.json` | Collection create/delete, details, card add/remove/edit (`update`), storage moves (`move`) |
| `storage` | `main.json/Binder A` | Storage definitions added, edited, removed |
| `deck` | `folder/name.ydk` | Save, import, rename, duplicate, move, delete (`metadata.restore_id` names the exact copy in `data/decks/.deleted/`, with which `POST /decks/restore` brings the deck back unchanged); deck details (favorite, tags, notes, cover, format) |
| `deck_folder` | `Tournament/2026` | Create, rename, delete (with moved or deleted decks), folder style |
| `card` | card id | Card database edits of up to 20 cards (one entry per card, field-level before/after) |
| `catalog` | `card_db/en` | `refresh_failed` when a refresh is refused (damaged overlay). Bulk catalog changes such as a database refresh: counts, ids, first diffs; the blob holds a compact diff (changed fields, added/removed/changed variants, removed cards in full). Price-only changes are counted (`stats.price_only`, `price_changed_ids`), not stored |
| `catalog_overlay` | language (`en`) | Local catalog edits kept across refreshes (`data/db/overlay.json`, see `docs/Catalog.md`), including the one-time migration |
| `catalog_set`, `catalog_sets` | set code, `sets` | Set list (`data/db/sets.json`): names, dates, images |
| `price` | `daily_card_pricing` | Price writes and imports (changed card/variant/source paths) |
| `banlist` | banlist name | Banlist downloads and edits |
| `settings` | `config`, `scanner_config` | Application and scanner settings |
| `api_key` | key id | Key create and revoke from Settings, the CLI or the API (public fields only) |
| `import_draft` | draft id | Reading a source, correcting rows (the first 20 changed rows before and after), throwing the draft away |
| `collection` and `ledger` with one `correlation_id` | | An import that was saved, or its undo: both parts belong together (`docs/Ledger.md`) |
| `ledger`, `sealed_product`, `opening` | transaction, product or opening id | Every operation of the ledger (`docs/Ledger.md`): changed records before and after, `metadata.operation_id` for undo, `metadata.ledger` to rebuild a damaged ledger line |
| `purchase`, `backup`, ... | | Free entity types for features that call the API below |

Collection saves compare against a cached snapshot of the last saved or loaded state (checked
against the file's size and modification time), so saving a large collection does not
re-read the old file. Saves that change nothing write no entry. UI preferences
(`data/ui_state.json`), the scan staging list and the scan review queue are working state,
not user data, and are not recorded.

## Concurrent edits

**The rule.** For every card, a merge contains the copies both sides started from, plus what was
really added and minus what was really removed on either side; a side that only moved or edited
copies does not change that count. If both sides took copies out of the same stack (moved, edited
or removed them), or one side edited copies the other moved away or removed, it is unclear whether
they mean the same copies: that is a conflict, never a guess. The one exception is a change made
twice, when both sides emptied the same stacks and the card looks exactly the same on both: it
counts once.

Whoever saves a whole collection or deck hands over the state it was loaded from. If the file
changed meanwhile, only the caller's own changes are applied on top of it. Collections follow the
rule above; two different values for the same field of a stack, a storage or the collection are a
conflict as well. Decks merge per section by card counts. On a conflict nothing is saved. If the file
was renamed or deleted meanwhile, the save is refused and the old file is not created again. The
history records what the save changed in the file.

A collection belongs to the file it was loaded from. `PersistenceManager.save_collection`
refuses to write it to another file (`WrongCollectionFileError`, also with `force`); a wanted
copy needs `save_as=True`, a new collection `create_collection`, which refuses a name that is
taken. The web app saves every change at once, on the server, on top of the file as it is; if that
fails, it says so and nothing was changed.
Earlier versions saved some seconds after an edit. What they could not save (a full disk, an
unanswered conflict) is in a recovery file next to the collection (`<collection file>.<time>.unsaved`,
`src/services/unsaved_edits.py`), and the app offers it until it is saved or discarded. The file is
renamed to `...saving.unsaved` while its edits are saved; if the app dies in between, you are asked
before they are saved again, because added copies would count twice. While another program has the collection
or the disk refuses the file, the edits can neither be saved nor discarded; the app keeps trying. A
damaged recovery file is shown with its name and stays until you discard it.
API clients use `ETag` and `If-Match` instead (see `docs/API.md`).

## Undo

Per-collection and per-deck changelogs under `data/changelogs/` still drive the undo
buttons. Undo no longer removes the last line: it appends an `undo` marker naming the undone
entry, and the audit log gets an `undo` entry whose `before` is the original change and
whose `after` is its inverse. The save that applies the inverse is recorded as a normal
`update`. Both share one correlation id (operation "Undo last change"). So the history
always shows the original change, the undo, and the compensating change.

Changelog entries are written only after the change they describe is saved, and the undo
marker only after the undo's own save succeeded (#600). A refused save (see "Concurrent
edits") leaves the changelog as it was, so Undo Last reverts the last change that really was
saved, and a refused undo can be retried. The entry of a collection save is built from the file
before and after it, under the file's lock (`undo_service.save_and_log`, usable without a page):
after a merge or "Overwrite with mine" it says what really changed in the file, and a save that
changed no card writes none.

Setting a quantity (API `PATCH .../cards/{id}`, batch `set`, the quantity fields in the UI) is
written as the `ADD` or `REMOVE` of the difference to the previous quantity, so undoing it
restores the previous quantity (5 -> set 10 -> undo -> 5). The changelog format is unchanged.
Older `SET` entries do not record the previous quantity; Undo refuses them with a message
instead of guessing.

Each change also carries `stacks`: every stack it touched, before and after, with quantity,
purchase cost, dates, value and slot. Undo puts exactly that back (#608). An `EDIT` changed a
stack's price, date or value but not the number of copies. If the stack was changed again since,
only this change's copies and cost are reverted. Undo refuses, and says why, if the change is not in
the file any more: fewer copies than an addition left there, more than a removal left, or an edited
value that was changed again.
Entries of older versions have no `stacks`: their copies come back with an unknown price, and Undo
can only check that copies it takes out are there. Undo
works on the current file under its lock (`UndoService.undo_last`), so two pages cannot undo the
same change twice.

A changelog entry and the history of the same save share one `correlation_id`, so an event of the history
finds the change to undo. Entries written before that have none; they are undone from "Undo last" only.

### Undo of decks

`src/services/deck_undo.py`: every action of `DeckLibraryService` that changes decks or their folders writes one record into
`data/decks/.undo/` (the newest 3,000 are kept, the backup contains them). It holds the parts of the action with what was there
before and after. Its id starts with `deck-` and contains the correlation id, so its event in the history has the same undo.

- Undo is a change like any other, made with the same functions, and can be undone itself: the first change stands again ("Done again").
  It takes back every part or none. A record also keeps who made the change, from where (`by`).
- Files, notes, tags, stars and styles come back exactly. If other cards of the deck changed since, only the cards of this action
  are taken back. Everything else must be as the action left it; if not, the answer says what changed.
- Later names of decks and folders are followed.
- New code that changes decks has to go through `DeckLibraryService`; several calls inside `library.undo.operation("...")` are
  one action. If a record cannot be written, the change is saved and has no undo.

An event with several changes that were made one after the other (one program, one correlation id) is not undone in part: the
answer names how many changes it has. A renamed collection keeps its events.

The changelog follows a rename. If both files are present after an interruption, a matching rename in history
means the old name was used again. The new collection under that name keeps its own changelog and scans,
even if it is an exact copy. Bringing back old collections after a merge requires their names to be free,
including differences in case or how accents are stored.

When a collection is deleted, it is put into `data/changelogs/deleted/`, so a new
collection of the same name starts without it; it comes back when a collection with the same name and the same cards
is made again. An undo finds its collection by the changelog that knows the change; the file name counts only if
none does.

## Legacy changelogs

Changes made before the audit log exist only in `data/changelogs/*.log` and
`data/changelogs/decks/*.log`. **Settings → Data**,
`POST /api/v1/history/legacy-import` (admin) or `python -m src.cli history import-legacy`
copies them into the history; a restore does it automatically. Every line becomes an entry with
source `legacy`, the line's original timestamp, one correlation id per file and
`metadata.legacy` (file, line, original id). Single changes carry `quantity_delta`; an undo
marker's `before` is the change it undid. A legacy batch (for example "Bulk Updated 97
stacks") stays one `bulk_update` entry with its changes in `after`; `quantity_delta` counts
`UPDATE` changes as 0 (same copies, new properties) and `metadata.updates` lists, per updated
card, the properties that changed (old → new) when the line recorded the old values. Ids are derived from file, line and content, so running
it again adds nothing. The changelogs are still written next to the audit log (Undo uses them),
so per file, lines at or after the first native history entry of that collection or deck are
counted as `superseded` and not imported; a file without native history is imported in full.
Because the changelog line is written at once and the history entry only after the debounced
save, a line up to 10 seconds before that first entry also counts as `superseded`, but only when
a history entry of the same collection or deck within 10 seconds after it names the same card(s)
with a matching action; otherwise it is imported.
`data/audit/legacy_import_report.json` accounts for every line (converted, already present,
superseded, blank, unreadable with reason). The original files stay.

## Reading the history

- **UI:** the **History** page (`/history`) filters by entity type, entity id (prefix),
  actor, source, action, date range and free text, newest first, 50 per page. Expanding an
  entry shows before/after; "Show related changes" lists the rest of its operation. The page
  accepts the same filters as URL query parameters, for example
  `/history?entity_type=deck&q=Blue-Eyes`.
- **API:** `GET /api/v1/history` with `entity_type`, `entity_id`, `actor`, `source`,
  `action`, `since`, `until` (inclusive ISO date or date-time; a bare date for `until` covers
  the whole day),
  `q` (text), `correlation_id`, `limit` (1-500, default 50), `offset`.
  Also `via`, and `with_total=true` to count every match. Returns
  `{items, total, limit, offset, has_more}`; `total` is `null` when the search stopped
  early, so use `has_more` for paging. Reading needs the `read` scope.
  `entity_id` also matches everything below it, and may leave out `.json` or `.ydk`.
  `GET /api/v1/history/{id}` returns one entry, `GET /api/v1/history/{id}/full` its full
  before/after, and `GET /api/v1/history/status` the spool state and the disk space used
  (`storage`: log and blob files and bytes, also shown on the History page).

### Events

`GET /history/events` tells the same log as a person would: everything written under one correlation id is one
event ("3 cards added", "Bought from a shop"), newest first, with its kind, copies added, removed and moved, the
first pictures, purchase or sale, and whether it was undone. Copies that left one stack and came to another of the
same card count as moved if only their place is another one, else as changed (condition, edition, language, or
the printing in a correction); only what is left counts as added or removed. Filters: `kind` (`added`, `removed`, `moved`, `changed`,
`bought`, `sold`, `opened`, `banlists`, `decks`, `updates`, which has the ban lists too) and `collection`, which
leaves out what only concerns other collections. Without `view` the answer has everything. `view=cards` leaves out
what is not about cards or ban lists (prices, exchange rates, sets, decks, settings, empty storages, new prices of
copies); `hidden` then counts it for the stretch of this page.
Events of decks name them in `decks` and `folders`; `deck_pictures` has the cover or key cards of each deck.
What only follows from another event is left out and stands in the log alone: the kept scan of a saved card, the
place kept in a pack for a card to be decided (`Event.beside`; an entry says so with `metadata.by_itself`).
Pages go on with `before=<next>`, so new events do not shift them. `GET /history/events/{id}` adds up to 500 cards;
`lines`, what happened to the copies of each stack with set code, rarity, condition, language, edition and storage, up
to 500 of each kind, with `before` for moved and changed copies (`null`: older entries do not know it); and
`undo`: an `operation_id` for `POST /undo`, `decks` for `POST /decks/restore`, or the reason why not.
`GET /history/totals?start=...&start=...` counts the copies added and removed in each period. A move or a corrected set
code or rarity is in neither number, also if it was done together with something else.

`src/services/history_events.py` keeps the events in memory and reads only what was appended to the log since. The
first reading takes about 1.4 seconds for 100,000 entries (110 MB) and is done in the background when the app starts;
after that a page takes a few milliseconds. The kind of an event comes from entity type, action and the ledger's
operation, so a new entity type needs a line there, else it is shown as "other".

## For developers: recording changes

Changes that go through `PersistenceManager`, `ygo_service.save_card_database`,
`PricingService`, `BanlistService`, `ConfigManager` or `DeckLibraryService` are recorded
automatically. New data files need their own call:

```python
from src.core.audit import audit, audited, io_bound

audit.record(
    "purchase", purchase_id, "create",
    before=None, after=purchase_dict,
    summary="Bought 3x Ash Blossom on Cardmarket",
    reason=None,              # optional
    correlation_id=None,      # optional; defaults to the surrounding batch
    source=None,              # optional; defaults to the batch, then the actor's source
    metadata={"total": 12.5}, # optional
)

with audit.batch("Restore backup", source="system", reason="Migration") as correlation_id:
    ...  # everything recorded here shares correlation_id and the operation label

@audited("Price discovery run", source="api")  # same as wrapping the method in audit.batch
async def discover_prices(...): ...

await io_bound(blocking_save, ...)  # in a worker thread; keeps the actor and batch
```

- Record after the write succeeds, with only what changed in `before`/`after`. Use
  `src.core.audit_snapshots.record_document_change(entity_type, entity_id, old_doc, new_doc)`
  for JSON documents.
- `audit.record` never raises; a failed write goes to the spool (see above).
- Hold `src.core.file_locks.lock_for(path)` from reading the old state through the write and
  the `audit.record` call.
- The actor comes from `src.core.actor_context` (`get_current_actor()`, `acting_as(actor)`).
  For blocking calls use the shared `src.services.async_utils.io_bound` (also importable as
  `src.core.audit.io_bound`), which carries it into the worker thread.
