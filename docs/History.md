# History (audit log)

OpenYuGi keeps an append-only history of every change to your data: who made it, through
which channel, what it looked like before and after, and which other changes belong to the
same operation. Entries are never edited or deleted. An undo is recorded as a new entry.

## Where it is stored

- `data/audit/YYYY-MM.jsonl`: one JSON object per line, one file per UTC month.
- Each entry is appended with a single write under a file lock and then `fsync`ed, so a
  crash loses at most the entry being written, and concurrent writers (threads or
  processes) never mix their lines. A half-written last line is skipped when reading, and
  the next entry starts on a new line.

## Entry format (`schema_version: 1`)

| Field | Meaning |
|---|---|
| `id` | Unique id, sortable in write order |
| `timestamp` | UTC, ISO 8601 with milliseconds (`...Z`) |
| `actor` | `{kind, name, key_id}`: `user`/`api_key`/`system`; the owner appears under the configured username (`local-user` only if none is known) |
| `source` | `ui`, `api`, `mcp`, `import`, `scan` or `system` |
| `entity_type`, `entity_id` | What changed, see the table below |
| `action` | `create`, `update`, `delete`, `rename`, `move`, `import`, `undo`, `bulk_update`, ... |
| `before`, `after` | Only the parts that changed (`null` for create/delete sides) |
| `summary` | One readable line |
| `operation` | Label of the batch, for example `Yugipedia set import` |
| `reason` | Optional free text |
| `correlation_id` | Shared by every entry of one operation or save |
| `metadata` | Counts (`stats`), `quantity_delta`, truncation flags, ... |

Values under secret-looking keys (`password`, `*_hash`, `token`, `api_key`, `salt`,
`secret`, ...) are written as `[redacted]`.

## What is recorded

| Entity type | Entity id | Recorded by |
|---|---|---|
| `collection` | `main.json` | Collection create/delete, details, card add/remove/edit (`update`), storage moves (`move`) |
| `storage` | `main.json/Binder A` | Storage definitions added, edited, removed |
| `deck` | `folder/name.ydk` | Save, import, rename, duplicate, move, delete; deck details (favorite, tags, notes, cover, format) |
| `deck_folder` | `Tournament/2026` | Create, rename, delete (with moved or deleted decks), folder style |
| `card` | card id | Card database edits of up to 20 cards (one entry per card, field-level before/after) |
| `catalog` | `card_db/en` | Bulk catalog changes such as a database refresh (counts, ids, first 50 diffs) |
| `price` | `daily_card_pricing` | Price writes and imports (changed card/variant/source paths) |
| `banlist` | banlist name | Banlist downloads and edits |
| `settings` | `config`, `scanner_config` | Application and scanner settings |
| `api_key`, `backup`, ... | | Reserved for features that call the API below |

Collection saves compare against a cached snapshot of the last saved or loaded state (checked
against the file's size and modification time), so saving a large collection does not
re-read the old file. Saves that change nothing write no entry. UI preferences
(`data/ui_state.json`), the scan staging list and the scan review queue are working state,
not user data, and are not recorded.

## Undo

Per-collection and per-deck changelogs under `data/changelogs/` still drive the undo
buttons. Undo no longer removes the last line: it appends an `undo` marker naming the undone
entry, and the audit log gets an `undo` entry whose `before` is the original change and
whose `after` is its inverse. The save that applies the inverse is recorded as a normal
`update`. So the history always shows the original change, the undo, and the compensating
change.

## Reading the history

- **UI:** the **History** page (`/history`) filters by entity type, entity id (prefix),
  actor, source, action, date range and free text, newest first, 50 per page. Expanding an
  entry shows before/after; "Show related changes" lists the rest of its operation. The page
  accepts the same filters as URL query parameters, for example
  `/history?entity_type=deck&q=Blue-Eyes`.
- **API:** `GET /api/v1/history` with `entity_type`, `entity_id`, `actor`, `source`,
  `action`, `since`, `until` (inclusive ISO date or date-time; a bare date for `until` covers
  the whole day), `q` (text), `correlation_id`, `limit` (1-500, default 50), `offset`.
  Returns `{items, total, limit, offset, has_more}`. `GET /api/v1/history/{id}` returns one
  entry.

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
- `audit.record` never raises; a failed audit write is logged as an error.
- The actor comes from `src.core.actor_context` (`get_current_actor()`, `acting_as(actor)`).
  NiceGUI's `run.io_bound` does not carry context variables into its worker thread: use
  `src.core.audit.io_bound` (or run the call inside `contextvars.copy_context()`) when the
  blocking call writes audited data on behalf of a request.
- API keys: record `create`, `rotate`, `revoke` and `delete` as
  `audit.record("api_key", key_id, action, before=..., after=...)` with the key's name,
  scopes and status only. Key values are never passed; fields such as `key_hash` and `salt`
  are redacted anyway.
