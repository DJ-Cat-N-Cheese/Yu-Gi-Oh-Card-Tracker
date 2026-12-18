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

## One-time migration

Databases edited before the overlay existed are migrated at their first refresh, per
language, by comparing the local file with the fresh download:

- cards only in the local file become custom cards;
- variants with a random (non-derived) id become added variants;
- variants whose id is the derived id of a downloaded printing but whose code, rarity or
  image differ become edits (this is how an earlier prefix rename or variant edit looks).

Not derived, because a fresh download cannot tell them apart from upstream changes:
card text edits (vs. an upstream errata), variant and card deletions (vs. printings new
upstream), and prefix renames as rules (they become per-variant edits, so printings added
upstream to the old prefix later are not renamed). Re-apply such changes once after the
upgrade. The language's `migrated_at` records that the migration ran.
