# Card database and local edits (catalog overlay)

The card database (`data/db/card_db.json`, `card_db_<lang>.json` for other languages) is a
cache of [YGOPRODeck](https://db.ygoprodeck.com/api-guide/). **Update card database**
(Settings) or `POST /api/v1/db/refresh` downloads it again.

Everything you change locally is also kept in **`data/db/overlay.json`**, the catalog
overlay. It is applied on top of the database on every load and after every refresh, so
local changes survive refreshes:

| Change | Where | Kept as |
|---|---|---|
| Card text and stats (name, text, archetype, ATK/DEF, level, ...) | DB Editor → card → **Edit Card Details**; `PATCH /db/cards/{id}` | field edits |
| Variant edit (set code, rarity, artwork, Cardmarket URL) | DB Editor → **Save Changes**; `PATCH /db/cards/{id}/variants/{variant_id}` | edit of that variant |
| Variant delete | DB Editor → **Delete Variant**; `DELETE .../variants/{variant_id}` | tombstone |
| Variant add, add rarity to a set, missing variants added by Bulk Add or Scan | DB Editor; `POST .../variants`; `POST /db/sets/{prefix}/rarities` | added variant |
| Set prefix rename | DB Editor → Sets → **Save Changes**; `POST /db/sets/{prefix}/rename` | rule (also renames printings a later refresh brings with the old prefix) |
| Set delete | DB Editor → Sets → **Delete Set**; `DELETE /db/sets/{prefix}` | rule |
| Custom card | Yugipedia import (**+ New Card Info**, Browse Sets import); `POST /db/cards` | full card record |
| Card delete | `DELETE /db/cards/{id}` | card tombstone (a custom card is simply forgotten) |

After a refresh no printing appears twice: when a rename or edit makes two variants
identical, the one whose variant id your collections already use is kept.

Prices (`set_price`, `card_prices`) and `cardmarket_url` values written by the price tools
are not local edits; they come from their sources.

## File format (`schema_version: 1`)

```json
{
  "schema_version": 1,
  "updated_at": "2026-12-18T10:00:00.000Z",
  "languages": {
    "en": {
      "migrated_at": "2026-12-18T10:00:00.000Z",
      "set_rules": [
        {"op": "rename", "old": "LOB", "new": "LOB2", "at": "..."},
        {"op": "delete", "prefix": "XYZ", "at": "..."}
      ],
      "cards": {
        "46986414": {
          "fields": {"desc": "Edited text"},
          "variants": {
            "<variant_id>": {"op": "edit", "match": {"set_code": "SYE-001", "set_rarity": "Super Rare", "card_image_id": 46986414}, "data": {"set_rarity": "Ultra Rare"}},
            "<variant_id>": {"op": "delete", "match": {"set_code": "...", "set_rarity": "...", "card_image_id": 1}},
            "<variant_id>": {"op": "add", "data": {"set_code": "...", "set_rarity": "...", "set_name": "...", "card_image_id": 1}}
          }
        },
        "909942312": {"card": {"id": 909942312, "name": "Homebrew", "type": "Spell Card", "frameType": "spell", "desc": "..."}},
        "12345678": {"deleted": true}
      }
    }
  }
}
```

- Set rules apply in order, to every variant; then per-card operations. Edits and deletions
  find their variant by `variant_id`, else by `match` (the original set code, rarity and
  image, with set rules applied). Applying the overlay twice changes nothing.
- Every write holds the file's lock, is atomic, and is recorded in the history
  (`entity_type` `catalog_overlay`, plus the `card`/`catalog` entries of the database save).
- **Backups (#572)** include `data/db/overlay.json` as is. `GET /api/v1/db/overlay` returns
  the document, `PUT /api/v1/db/overlay` (admin) validates and replaces it and applies it
  to the loaded databases. Replacing the overlay does not undo edits already written into
  `card_db.json`.

## Conflicts

A variant edit or prefix rename that would make two variants of a card the same printing
(same set code, rarity and artwork) is refused (`409` with the conflicting variants; a
notice in the DB Editor), so variant ids your collections use never disappear. Edit or
delete the other variant first.

## Damaged overlay file

Every save also writes `data/db/overlay.last-good.json`. If `overlay.json` cannot be read
or validated, loading uses the last good copy and the DB Editor and
`GET /api/v1/db/overlay/summary` (`overlay_error`) report the problem; one entry that
cannot be applied is skipped and logged. A **refresh is refused** (history entry
`catalog` / `refresh_failed`, API `409`) until the file is fixed or restored, so local
edits are never dropped silently. `PUT /api/v1/db/overlay` validates a document and
applies it to copies of the loaded databases before replacing the file.

## One-time migration

Databases edited before the overlay existed are migrated once per language: at the first
start of the new version (in the background), at the first refresh, or with
`POST /api/v1/db/overlay/migration` (admin). It downloads the upstream database and
compares the local file with it:

| Local difference | Becomes |
|---|---|
| Card only in the local file | custom card with its variants |
| Card text or other field differs | field edit, **marked for review** (it may be an upstream errata, not your edit) |
| Variant with a random id | added variant |
| Variant whose id belongs to an upstream printing but whose code, rarity or artwork differ (e.g. an earlier prefix rename) | variant edit |
| Upstream printing or whole card missing locally | **possible deletion**: listed in the report only, nothing is hidden |

Before writing anything it keeps a one-time copy of the database in
`data/db/pre_overlay/card_db*.json` (never overwritten) and writes
`data/db/pre_overlay/migration_report_<lang>.json` with every derived entry grouped by
kind. The DB Editor shows a notice with a **View report** button;
`GET /api/v1/db/overlay/migration/report` (admin) returns the report and
`GET /api/v1/db/overlay/migration` the status (`pending`, `deferred`, `done`, `failed`, counts, and
`needs_review` / `review`: what is still undecided, counted against the current overlay).
To undo a kept text edit that was really an errata, use **Use upstream text** in the report
or `DELETE /api/v1/db/cards/{id}/edits` (the next refresh restores the upstream text).
Add `variant_id=` to undo one variant's add, edit or deletion. Custom cards are refused
(`400`): their record is the card itself, so edit or delete the card instead.

### Possible deletions

A printing in the upstream database but missing from the old file is usually just newer
than its last download (the set list even dates announced sets in the future), so the
migration never hides one. Each row (`v:<card>:<variant>` or `c:<card>` for a whole card)
shows the set, its release date, a reason and a state: `pending`, `applied` or
`dismissed`. In the report dialog, or with
`POST /api/v1/db/overlay/migration/possible-deletions` (admin,
`{"action": "apply" | "dismiss" | "undo", "ids": [...]}`; no `ids` means every eligible row):

- **apply** hides the chosen printings (overlay tombstones, history entry);
- **dismiss** keeps them and marks them reviewed;
- **undo** puts applied ones back at once and reopens dismissed ones.

Real deletions stay listed until decided, and the pre-migration copy keeps the old file.

If the upstream database cannot be downloaded the migration is **deferred**: the copy is
kept, the status records the error, no overlay entry is written, and it retries every
15 minutes while the app runs. Running it again after it is done changes nothing.

Each language stands alone: if one fails, its status becomes `failed` with `last_error`, the
other languages still migrate, and it runs again at the next start or with the POST above.
Printings without a set code (e.g. Stainless Steel promos, `"set_code": ""`) are matched
by variant id, then by set name, rarity and artwork; coded printings keep matching by code,
rarity and artwork.

Languages migrate one after another (one upstream download in memory at a time). Each one
needs roughly 400 MB above the app's normal memory while it runs (the English, German,
French, Italian and Portuguese databases of December 2026).

**Small servers:** set `OPENYUGI_OVERLAY_MIGRATION=defer` to skip the migration at
startup. The app then works on its old `card_db*.json` as before, builds no overlay, and
the status reads `deferred` (with `deferred_by`). A refresh or
`POST /api/v1/db/overlay/migration` still runs it.

**Backups and moves (#572):** export from an instance whose migration status is `done` for
every language, or run the migration first. To move an instance that cannot migrate (for
example a small server), export with `allow_pending_migration` (API:
`GET /api/v1/backup/export?allow_pending_migration=true`; CLI: `--allow-pending-migration`).
The bundle carries the unmigrated databases unchanged, and its manifest lists each
language's status under `overlay_migration`. The instance it is restored on sees the
migration as `pending` and runs it (at startup or with the POST above). It keeps the same
edits and lists the same possible deletions as a run on the old instance.
