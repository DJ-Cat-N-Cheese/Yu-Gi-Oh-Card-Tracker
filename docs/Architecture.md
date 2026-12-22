# Architecture & Data Model

This guide is the technical deep dive for OpenYuGi: how the application is put together, the rules that keep it consistent, how a collection change flows from click to disk, and how a user's collection is actually modeled on disk.

If you are changing implementation code, read [`AGENTS.md`](../AGENTS.md) as well — it is the authoritative architectural manual for contributors and coding assistants.

## Technology stack

OpenYuGi is a server-rendered Python application built with **NiceGUI**, **FastAPI**, **Pydantic**, and local filesystem persistence. There is no SQL or NoSQL database; persistent state lives in ordinary files beneath `data/` (see [Local data, backups, and offline use](../README.md#-local-data-backups-and-offline-use) in the README).

## Repository layout

| Directory | Responsibility |
| --- | --- |
| `src/core/` | Domain models, configuration, persistence, constants, and changelogs; no UI code |
| `src/services/` | Collection mutation, APIs, authentication, pricing, images, imports, storage, and other integrations |
| `src/services/scanner/` | Computer-vision models, pipeline, worker manager, and scan events |
| `src/ui/` | NiceGUI pages, layout, theme, and page controllers |
| `src/ui/components/` | Reusable card, filter, structure-deck, and ambiguity components |
| `src/api/` | Authenticated FastAPI request models and `/api/v1` routes |
| `tests/` | Automated test suite |
| `docs/` | Feature guides and screenshots |
| `data/` | Runtime user data and caches; ignored by Git |

## Important implementation rules

1. **Use `CollectionEditor` for card inventory mutations.** It creates and removes parent nodes, merges equivalent entries, generates variant IDs, and performs storage transfers consistently. UI code must not mutate `Collection.cards` directly.
2. **Keep the UI event loop non-blocking.** Filesystem operations, network calls, and heavy computation must run through `await run.io_bound(...)`, an asynchronous client, or a dedicated worker thread.
3. **Deep-copy mutable Pydantic state for snapshots.** Use `model.model_copy(deep=True)` when an undo snapshot or isolated working copy is needed.
4. **Preserve card identity semantics.** Alternate-art IDs need to resolve to their base ID for gameplay ownership and banlist calculations while remaining distinct for collector inventory.
5. **Keep API metadata transient.** A collection stores ownership state, not a duplicate of the full `ApiCard` database.
6. **Update NiceGUI only from its UI context.** Background scanner threads emit queued events; they do not call `ui.notify` or mutate components directly.

7. **Change purchase cost only through `src/core/stack_cost.py`.** Adding, moving, merging and undoing conserve the number of copies and the known cost; an unknown price stays unknown. Copies without a known price leave a stack first.
8. **Take the collection and its file name together, once, before the first `await`.** The user can switch collections while a handler waits. Pages use `CollectionSaving` (`src/ui/collection_saving.py`): `editing()`, `record(...)`, `schedule_collection_save(...)`.

## Collection transaction flow

```text
UI or API request
    ↓
Load Collection Pydantic model
    ↓
CollectionEditor.apply_change(...) / move_card(...)
    ↓
Record supported changelog operation
    ↓
PersistenceManager saves a full replacement file
    ↓
Refresh the affected UI state
```

## Drag and drop

Bulk Add and Storage use SortableJS in the browser. A frontend `onAdd` handler dispatches a `card_drop` event containing the card and source/target identifiers. The Python handler validates the event, performs the backend mutation, saves the collection, and refreshes the rendered content.

## Authenticated API

The application includes authenticated `/api/v1` endpoints for collection listing and mutation, card and set reference data, imports, changelog access, and API key management. Routes accept the browser session or `Authorization: Bearer <api key>`; keys carry a hierarchical scope (`read` ⊂ `write` ⊂ `admin`) enforced per route by the dependencies in `src/api/auth.py`. The middleware also sets the request-scoped actor (`src/core/actor_context.py`) that services read to attribute changes. Unauthenticated API requests receive HTTP 401 and insufficient scope HTTP 403. OpenAPI docs are served at `/api/docs`. See [REST API](API.md) for keys, scopes, errors and examples.

## Scanner threading model

The `ScannerManager` performs processing on a dedicated worker thread. It places requests on a queue and emits lifecycle events; the NiceGUI page consumes those events with a timer instead of updating UI objects directly from the worker thread. This is the concrete application of implementation rule 6, and it is why the scanner never blocks the UI event loop even while running heavy computer-vision models.

For the full scanner pipeline, matching algorithm, and Debug Lab reference, see [Card Scanning](CardScanning.md).

## Collection data model

The collection hierarchy separates card identity, printing identity, and physical copies:

```text
Collection
└── CollectionCard                 base card identity (`card_id`)
    └── CollectionVariant          set + rarity + artwork (`variant_id`)
        └── CollectionEntry        condition + language + edition + location
```

- `CollectionCard` groups an abstract card identity by API card ID.
- `CollectionVariant` identifies a printing. Its deterministic ID incorporates card ID, set code, rarity, and image ID so alternate artwork remains distinct.
- `CollectionEntry` represents a physical stack. Entries with the same condition, language, first-edition flag, and storage location share one quantity.
- `ApiCard` reference objects come from the local API cache and are joined at runtime. They are not serialized into a user's collection.

A shortened collection file looks like this:

```json
{
  "name": "Main Collection",
  "description": "Personal cards",
  "storage_definitions": [
    {
      "name": "Binder 1",
      "type": "Binder",
      "description": "Main trade binder"
    }
  ],
  "cards": [
    {
      "card_id": 46986414,
      "name": "Dark Magician",
      "variants": [
        {
          "variant_id": "deterministically-generated-id",
          "set_code": "LOB-EN005",
          "rarity": "Ultra Rare",
          "image_id": 46986414,
          "entries": [
            {
              "condition": "Near Mint",
              "language": "EN",
              "first_edition": true,
              "quantity": 2,
              "storage_location": "Binder 1",
              "purchase_price": 12.5,
              "priced_quantity": 1,
              "market_value": 0.0,
              "purchase_date": null
            }
          ]
        }
      ]
    }
  ]
}
```

`purchase_price` is the average of the copies whose price is known. `priced_quantity` says how many that
are; `null` means all of them. No price (`null`, or the `0.0` older versions wrote) means unknown, never
free. In the example, one of the two copies cost 12.50 and the price of the other is unknown.

Going back to a version without `priced_quantity`: it reads the file, but its first save drops the field, so a
partly priced stack then counts as fully priced (4 copies, 2 of them bought at 9.00: cost 36 instead of 18). Keep a
backup from before going back.

Collection files are loaded into Pydantic models and saved by replacing the full file through the persistence layer. Do not edit a collection while OpenYuGi is running; the next application save may overwrite the external change.
