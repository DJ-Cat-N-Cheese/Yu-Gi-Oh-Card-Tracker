# History (audit log)

OpenYuGi keeps an append-only history of every change to your data: who made it, through
which channel, what it looked like before and after, and which other changes belong to the
same operation. Entries are never edited or deleted. An undo is recorded as a new entry.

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

Values under secret-looking keys (`password`, `*_hash`, `token`, `api_key`, `salt`,
`secret`, ...) are written as `[redacted]`, and key-shaped text (`oyk_...`, `Bearer ...`) is
redacted anywhere, including summaries, reasons and ids.

## What is recorded

| Entity type | Entity id | Recorded by |
|---|---|---|
| `collection` | `main.json` | Collection create/delete, details, card add/remove/edit (`update`), storage moves (`move`) |
| `storage` | `main.json/Binder A` | Storage definitions added, edited, removed |
| `deck` | `folder/name.ydk` | Save, import, rename, duplicate, move, delete; deck details (favorite, tags, notes, cover, format) |
| `deck_folder` | `Tournament/2026` | Create, rename, delete (with moved or deleted decks), folder style |
| `card` | card id | Card database edits of up to 20 cards (one entry per card, field-level before/after) |
| `catalog` | `card_db/en` | `refresh_failed` when a refresh is refused (damaged overlay). Bulk catalog changes such as a database refresh: counts, ids, first diffs; the blob holds a compact diff (changed fields, added/removed/changed variants, removed cards in full). Price-only changes are counted (`stats.price_only`, `price_changed_ids`), not stored |
| `catalog_overlay` | language (`en`) | Local catalog edits kept across refreshes (`data/db/overlay.json`, see `docs/Catalog.md`), including the one-time migration |
| `catalog_set`, `catalog_sets` | set code, `sets` | Set list (`data/db/sets.json`): names, dates, images |
| `price` | `daily_card_pricing` | Price writes and imports (changed card/variant/source paths) |
| `banlist` | banlist name | Banlist downloads and edits |
| `settings` | `config`, `scanner_config` | Application and scanner settings |
| `api_key` | key id | Key create and revoke from Settings, the CLI or the API (public fields only) |
| `purchase`, `backup`, ... | | Free entity types for features that call the API below |

Collection saves compare against a cached snapshot of the last saved or loaded state (checked
against the file's size and modification time), so saving a large collection does not
re-read the old file. Saves that change nothing write no entry. UI preferences
(`data/ui_state.json`), the scan staging list and the scan review queue are working state,
not user data, and are not recorded.

## Concurrent edits

A page keeps the state of the collection or deck file it loaded. If the file changed before the
page saves (for example a card added through the API while the collection page is open), the
save applies only the page's own changes on top of the current file instead of overwriting it:
collection entries merge per field and quantities add up, decks merge per section by card
counts. If both sides changed the same field, or together removed more copies than exist,
nothing is saved and the page lists the conflicts and asks what to do. "Overwrite with mine"
lets the page win on those conflicts only; every other change made elsewhere is kept. "Reload"
drops the page's unsaved changes. A move on the page while the same copies were removed
elsewhere is a conflict too, so removed copies do not come back. If the file was renamed or
deleted meanwhile, the save is refused (the old file is not recreated) and the page offers a
reload. The history then records just the page's own change.

The same move made on both sides counts once; moving the same copies to two different places
is a conflict, so a merge never doubles cards.

A collection belongs to the file it was loaded from. `PersistenceManager.save_collection`
refuses to write it to another file (`WrongCollectionFileError`, also with `force`); a wanted
copy needs `save_as=True`, a new collection `create_collection`, which refuses a name that is
taken. Pages save about two seconds after an edit (`src/services/collection_autosave.py`). The
collection and its file are fixed when the save is scheduled; waiting edits are saved before the
page switches to another collection, after its browser tab was closed, and when the app stops.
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
saved, and a refused undo can be retried.

Setting a quantity (API `PATCH .../cards/{id}`, batch `set`, the quantity fields in the UI) is
written as the `ADD` or `REMOVE` of the difference to the previous quantity, so undoing it
restores the previous quantity (5 -> set 10 -> undo -> 5). The changelog format is unchanged.
Older `SET` entries do not record the previous quantity; Undo refuses them with a message
instead of guessing.

Each change also carries `stacks`: every stack it touched, before and after, with quantity,
purchase cost, dates, value and slot. Undo puts exactly that back (#608). An `EDIT` changed a
stack's price, date or value but not the number of copies. If the stack was changed again since,
only this change's copies and cost are reverted; if its copies are no longer there, Undo refuses.
Entries of older versions have no `stacks`: their copies come back with an unknown price. Undo
works on the current file under its lock (`UndoService.undo_last`), so two pages cannot undo the
same change twice.

## Legacy changelogs

Changes made before the audit log exist only in `data/changelogs/*.log` and
`data/changelogs/decks/*.log`. **Settings → Backup & restore → Import legacy changelogs**,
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
  the whole day), `q` (text), `correlation_id`, `limit` (1-500, default 50), `offset`.
  Also `via`, and `with_total=true` to count every match. Returns
  `{items, total, limit, offset, has_more}`; `total` is `null` when the search stopped
  early, so use `has_more` for paging. Reading needs the `read` scope.
  `GET /api/v1/history/{id}` returns one entry, `GET /api/v1/history/{id}/full` its full
  before/after, and `GET /api/v1/history/status` the spool state and the disk space used
  (`storage`: log and blob files and bytes, also shown on the History page).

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

await io_bound(blocking_save, ...)  # like run.io_bound, but keeps the actor and batch
```

- Record after the write succeeds, with only what changed in `before`/`after`. Use
  `src.core.audit_snapshots.record_document_change(entity_type, entity_id, old_doc, new_doc)`
  for JSON documents.
- `audit.record` never raises; a failed write goes to the spool (see above).
- Hold `src.core.file_locks.lock_for(path)` from reading the old state through the write and
  the `audit.record` call.
- The actor comes from `src.core.actor_context` (`get_current_actor()`, `acting_as(actor)`).
  NiceGUI's `run.io_bound` does not carry context variables into its worker thread: use
  the shared `src.services.async_utils.io_bound` (also importable as
  `src.core.audit.io_bound`), or `run.io_bound(in_current_context(func), ...)`.
