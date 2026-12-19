# Card database and local edits (catalog overlay)

The card database (`data/db/card_db.json`, `card_db_<lang>.json` for other languages) started as a
cache of [YGOPRODeck](https://db.ygoprodeck.com/api-guide/). It is updated with the **reviewed
update** below (Settings → **Card database update**), not by downloading it again blindly.

## Duplicate passcodes

An old refresh left some cards twice in a card file: the same passcode as an OCG/YGOPRODeck copy and a
TCG copy, each with its own printings. On load the app logs them, and until they are merged:

* edits of such a card (DB Editor, `PATCH /db/cards/{id}`, variant add/edit/delete) are refused, and
  `DELETE /db/cards/{id}` returns 409;
* the reviewed update neither proposes nor applies nor undoes anything for it.

`GET /api/v1/db/duplicates` lists each duplicated passcode with both copies, the field differences and
the printings. **Merge** (Settings → Card database update shows a warning with "Merge duplicates";
`POST /api/v1/db/duplicates/merge` with `dry_run: false`) makes one card per passcode:

* every printing of every copy, by variant id; a printing that repeats another one (same set code,
  rarity and artwork) is dropped only when no collection uses its variant id;
* every artwork;
* per field the value Yugipedia confirms (the update's cached Yugipedia list), else the non-empty one,
  else the first copy's. The merge works on the file as stored (base values), so local edits (overlay)
  still apply on top; the report shows the base name and, as `shown_name` / `local_edit_shown`, what a
  local edit keeps showing;
* a local printing edit of a dropped printing moves to the kept one with the same set code, rarity and
  artwork; one that is redundant (an add of a printing the card already has, a delete, a second edit) is
  removed. The merge result lists both under `overlay_printing_edits`.

The merge is in the history; `POST /api/v1/db/duplicates/undo` puts the base copies and those local printing edits back where they
were (a
card changed since the merge is left alone and listed under `kept`). Decks reference passcodes and
collections reference card id + variant id, so both stay valid.

## Reviewed update (Yugipedia and YGOPRODeck)

**Check for updates (dry run)** (`POST /api/v1/db/update/check`) changes nothing. It

1. downloads YGOPRODeck's card list per language into `data/catalog_update/` (the catalog files
   are not touched; 5 requests);
2. reads every TCG card from [Yugipedia](https://yugipedia.com) with Semantic MediaWiki `ask`
   queries: 500 cards per request, paged by passcode, `maxlag=5`, one request per second, the
   configurable User-Agent of the image sync (`OPENYUGI_IMAGE_SYNC_USER_AGENT`). About 30 requests
   for the whole TCG; cached in `data/catalog_update/yugipedia_cards.json` and resumed where it
   stopped. `OPENYUGI_CATALOG_UPDATE_MAX_REQUESTS` (or `max_requests`) caps the real requests of one
   check (0: cache only); **Download again** (`refresh`) fetches both sources anew;
3. compares the catalog (local edits applied) with both sources, card by card and field by field,
   and saves the report (`data/catalog_update/report.json`).

Rules (conservative):

| What | Proposed when | Value from |
|---|---|---|
| Name (per language) | Yugipedia's name for that language differs | Yugipedia |
| Attribute, Level/Rank, ATK, DEF, Link rating, Scale, type/property | Yugipedia's value differs | Yugipedia |
| Archetype | YGOPRODeck's archetype is in Yugipedia's archetype/series list; preselected only when Yugipedia lists it as an archetype (not a "(series)", a "... counterpart", a "... support", "Signature move" and the like) | YGOPRODeck (Yugipedia's list is broader: never set from it alone) |
| Card text (English) | the texts differ and Yugipedia's says the same as YGOPRODeck's (markup removed) | YGOPRODeck (keeps the formatting) |
| New card | YGOPRODeck has it and Yugipedia lists it as released in the TCG | YGOPRODeck (ids, images, printings) |
| New printing | YGOPRODeck lists a set code and rarity the card does not have; preselected only when Yugipedia's set card lists have that code with that rarity, the set is released (English release date today or earlier; Yugipedia's set page, else the app's set list) and the rarity is a known one | YGOPRODeck (image, variant id), rarity spelled as the app knows it |

* **Preselected = safe** items: both sources agree and nothing looks odd; for printings also a known
  rarity, confirmed by Yugipedia, released. **Select only safe** (Settings) selects exactly these, on
  all pages of the current filter; `safe_only: true` does the same in the API. The report shows the
  counts: safe, needs review, not importable. The review list has a **Rarity** column (sortable, with
  a rarity filter; `GET /db/update/items?rarity=`).
* **Not importable: unknown rarity** (#638): a printing whose rarity the app does not know (`New`,
  `New artwork`, `2`, `3`, any typo the rarity mapping cannot fix) is not an item at all: it cannot be
  selected or applied (also not by id through the API, also from an older report) and is listed with
  its raw value (`GET /db/update/items?kind=not_importable`). Known spellings (`PLatinum Secret Rare`)
  are normalised, not dropped.
* **Sources disagree** (`review`): Yugipedia's value differs from YGOPRODeck's too; proposed with
  Yugipedia's value, not preselected.
* **Suspicious**: a value would be removed, a Link monster would get DEF, a Spell/Trap stats; not preselected.
* **Not proposed** (listed): YGOPRODeck changes Yugipedia does not confirm (`conflicts`), local edits
  Yugipedia disagrees with (kept; forget them in the DB Editor if Yugipedia is right), unreleased cards.
* "None" and 0 are the same for a Link monster's DEF/Level, level-less monsters and Spell/Trap
  stats; an ATK/DEF of `?` on Yugipedia keeps the catalog's value; DEF `None → 0` that Yugipedia
  confirms for a normal monster is a real 0 (e.g. Uria).
* **Released only** (#631): a new card is proposed only when Yugipedia's TCG status says it is
  released (not "Not yet released"), with only its confirmed printings; a new printing of a set whose
  release date is still ahead (e.g. Maze of Machines) is skipped; both are listed as skipped.
* **Printings** are checked against Yugipedia's set card lists (`[[Card number::~MZMC-EN*]]`, two set
  prefixes per request, most needed first; cached in `data/catalog_update/yugipedia_printings.json`).
  A prefix not asked yet (request budget) leaves its printings "not checked", for review. A rarity the
  app does not know (`2`, `New`, `New artwork`) is not importable; a rarity that differs only in spelling
  (`PLatinum Secret Rare`) is the printing the card already has.
* When the other languages' files are much older than English (they lack printings English has), the
  report says so in one sentence; that is expected, not an error. The check takes
  `released_only: false` for an opt-in.
* Fields with a local edit are never proposed: **your edits are never overwritten**.

**Apply** (`POST /api/v1/db/update/apply`; Settings: tick rows, **Apply selected**) writes the
selected items as local catalog edits in one go per language, kept in the overlay, so later updates
and refreshes keep them. Each item is checked against the catalog right before writing: a field with
a local edit made after the check, or whose value changed, is skipped as "changed since check" and
stays in the report. The history shows the apply (an overlay entry plus per-card entries with one
correlation id).

**Undo** (`POST /api/v1/db/update/undo`, default the last apply; Settings: **Undo last apply**)
restores the values and overlay entries the apply changed and removes the cards and printings it
added: the catalog is as before (tested byte for byte; card files keep exactly the keys they had, e.g.
no `cardmarket_url` in de/pt files). A card changed again after the apply is left
alone and listed under `kept`. The last 50 applies are kept in `data/catalog_update/applied.json`. Pick `ids`, `categories` (`rename`,
`field:def`, `new_card`, ...) or nothing for every preselected item; flagged items only by id or with
`include_flagged`. The API's default is `dry_run: true`.

**Advanced: raw refresh** (Settings, collapsed; `POST /api/v1/db/refresh`) is the old download that
takes YGOPRODeck's data as it is (local edits are re-applied). It is kept for repairs only. A missing
database file is still downloaded this way on first start.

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
