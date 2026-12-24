# OpenYuGi: manual for agents and developers

This file says what must not be broken, where things are, and how to run and test. If `README.md` says something else about how the code is built, this file counts. How each part works stands in `docs/`; read the guide of a part before you change it.

---

## 1. Rules that always apply

* **Files, no database.** Everything a user has lies in readable files under `data/`; `config.json` holds the settings. Both are private and ignored by git. A collection is loaded whole, changed in memory and written back as a whole file.
* **Never lose or double a card, and never guess.** What is not known (a price, a printing, an edition) is `None` and shown as unknown, never 0 and never the likeliest value. A question to the person is better than a wrong entry.
* **Changing a collection** goes through `CollectionEditor` and the services on top of it, never through `Collection.cards` in a route. A change that touches more than one store (collection, ledger, import, scans) goes through `src/services/operations.py`: completely or not at all, with one undo.
* **Every write leaves a history entry** and tells open pages (section 4.2).
* **Nothing slow in the event loop.** Files, network and heavy work run in `await io_bound(...)` from `src/services/async_utils.py`, in a worker, or in the scanner's own process. It keeps the context variables that say who made a change; a plain executor drops them.
* **Never try things out with real data.** The app reads `data/` and `config.json` from the folder it is started in. Use a checkout or a folder of your own, and invented cards, orders and names in tests.
* **The repository is public.** No personal data, keys, local paths, card pictures, prices of Cardmarket or model weights in code, tests, screenshots or commits.

---

## 2. Where things are

| Folder | What | Start reading at |
| :--- | :--- | :--- |
| `src/core/` | Models, files, settings, locks, history. Knows no pages | `models.py`, `persistence.py`, `file_locks.py`, `audit.py` |
| `src/services/` | What the app can do | `operations.py`, `collection_editor.py`, `ygo_api.py` |
| `src/services/scanner/` | Recognising cards | `core/engine.py`, `core/session.py` |
| `src/services/ledger/`, `src/services/sealed/` | Purchases, sales, sealed products, openings | `ledger/service.py`, `ledger/model.py` |
| `src/services/import_drafts/`, `src/services/importers/` | Reading orders and lists, asking, saving | `import_drafts/service.py` |
| `src/api/` | `/api/v1`: routes and their models (FastAPI, Pydantic) | `routes.py`, `common.py` |
| `src/web/` | The server around the API: start, sessions, live news, pictures, the built pages | `app.py` |
| `src/mcp/`, `src/cli.py` | MCP server for assistants, command line | `server.py` |
| `web/src/` | The pages (TypeScript, React): `app`, `ui`, `data`, `api`, `areas` | `app/router.tsx` |
| `web/e2e/` | Browser tests against the real server with invented data | `server.py`, `demo.py` |
| `tests/` | Python tests | `conftest.py` |

---

## 3. The collection (`src/core/models.py`)

1. **`Collection`**: cards and `storage_definitions` (boxes, binders).
2. **`CollectionCard`**: a card, by `card_id` (YGOPRODeck).
3. **`CollectionVariant`**: a printing. `variant_id` is made by `generate_variant_id` from card, set code, rarity and **artwork** (`image_id`); without a set code the set name counts too.
4. **`CollectionEntry`**: a stack of equal copies: condition, language, edition, storage, `quantity`. One more equal copy raises `quantity`; it makes no new entry.

* What copies cost changes only through `src/core/stack_cost.py`. `purchase_price` is the average price of `priced_quantity` copies; the price of the others is unknown. `priced_quantity: null` means that all copies of the stack have this price, not that it is unknown.
* Alternate artworks have ids of their own. For decks and ban lists they count as the base card, for collectors they are different.
* `ApiCard` (the catalog) is never saved into a collection.
* Own changes to the catalog live in `data/db/overlay.json` (`src/services/catalog_overlay.py`, `docs/Catalog.md`) and are applied at every load and refresh. Change the catalog only through the methods of `ygo_service`: a changed `ApiCard` saved with `save_card_database` is lost at the next refresh.

---

## 4. Services

### 4.1. Changing and undoing
* `CollectionEditor.apply_change(...)` adds, removes and sets quantities and removes empty parents; `move_card(...)` moves between storages.
* `operations.run(name, prepare, collection=...)` checks everything in memory first. One single write then decides; after a crash the next start finishes the rest or throws it away. Its docstring has the steps.
* An undo is a new change. It never deletes history.
* A merge of two collections keeps both old ones. If deleting them was interrupted, no start finishes it; a person decides on the page Merge (`collection_merges.py`).
* A printing that neither catalog nor collection knows is refused unless the request says `not_in_catalog`. Only a person who has the card can say that; never set it to get past the refusal.

### 4.2. History, locks, live pages (`docs/History.md`)
* Append-only log under `data/audit/`. Persistence, catalog, prices, ban lists, settings and decks write it by themselves. A new writer calls `audit.record(...)` (or `audit_snapshots.record_document_change`) after the successful write; several steps of one action belong into `audit.batch(...)`.
* Hold `file_locks.lock_for(path)` from reading the old state until the history entry is written. If you need several locks, take them in the order that the docstring of `src/core/file_locks.py` gives.
* `src/web/live.py` tells every open page what has changed, so a page never has to ask again and again.

### 4.3. Ledger, sealed products, openings (`docs/Ledger.md`)
* `data/ledger/journal.jsonl` is only added to. State, costs and pack counts are always worked out from it; never store such a number.
* Write only through `LedgerService.run` or the services on top of it.
* Money is whole cents. Divide only with `money.split` and `money.portion`. `None` is unknown, not 0.
* `src/services/ledger/` knows no game; what is special to Yu-Gi-Oh! stands in `src/services/sealed/yugioh.py`.
* Cardmarket orders are read by fixed rules only, no AI. The importer leaves addresses out; do not store any (what it cannot recognise is in `docs/ImportTools.md`).

### 4.4. Scanner (`docs/ScannerCore.md`, `docs/ScanSession.md`)
* `core/engine.py`: recognition runs in a process of its own, started with the first picture and ended when nobody scans. The server itself recognises nothing and loads no model.
* `core/session.py`: pictures in, items out. An item is `ready` only if card, set code, rarity, language, edition and artwork are all certain. Everything else is a question.
* **No wrong card saved by itself** comes before every other number. Every rule has a test that fails without it, and no rule is fitted to a single picture.
* `core/readers.py`: Apple Vision on a Mac, docTR on Windows and Linux.
* `src/services/scan_session.py` and its neighbours keep the list, the questions and saving; `scan_core.py` is their only way to the scanner.
* **One line for each card laid down.** It stays until a person removes or saves it, or it turns out to be the card before. Two equal neighbours count as two only if the page clearly saw the second being laid down, or a person says so (`_ask_doubled`). Otherwise the line that is there says quietly that the card was seen again (`seen_again`); one press counts one more. A card goes into an earlier line only if nothing read on it contradicts that line (`_contradict`); if it is not known, it keeps a line of its own.
* `second_look.py`: a small language model (Qwen3-VL), optional and off at first. It helps only where the scanner left something open, and never against what the scanner read.

### 4.5. Pictures and prices
* `image_manager.py` fetches a card picture when it is first needed and keeps it: `{id}.jpg`, `{id}_high.jpg`. Do not load pictures from the internet anew that are already there; the source asks for that.
* Browsers keep a picture with `?v=` for a year (`src/web/media.py`), so a changed one needs a new version in its address.
* Structure and starter decks are kept in `data/sources/decks.json` (`deck_lists.py`) and show without a connection. No page waits for a site that does not answer.
* How the value of a card is found stands in `docs/Prices.md`. Prices are fetched in the background (`docs/Updates.md`).

---

## 5. The pages (`docs/Architecture.md`, "Web app")

* A page talks to the server only through `/api/v1`, with the generated types.
* An area (`web/src/areas/<name>/`) imports only its own files and those of `ui`, `data` and `api`, never another area. The linter checks it.
* Look in `ui/` for a part before you build one; with the development server running, `/dev/components` shows them all. Colours, sizes and times come from `styles/tokens.css`.
* Everything that saves uses `useChange` (`data/change.ts`). Moving goes through `useMove` (`data/move.ts`): it shows moves at once, sends them one after the other, and keeps those that still wait on top of newer data.
* Remembered choices: `data/preferences.ts` and `data/choice.ts`.
* Never edit `web/openapi.json` or `web/src/api/schema.d.ts` by hand, not even after a merge conflict. Make them anew (6.2).
* **The built pages are committed** (`src/web/dist`), so nobody needs Node to run the app. After every change in `web/` that reaches the pages, run `npm run build` with **Node 22** and commit the result too, or the check "The committed build is current" fails on GitHub. Never merge these files by hand: after a conflict, build again.

---

## 6. Working on it

### 6.1. Set up and run
Python **3.11** and Node **22**:

```bash
python -m venv venv && source venv/bin/activate
python -m pip install -r requirements.txt -r requirements-test.txt
(cd web && npm ci --ignore-scripts && npm run build)
python main.py --port 8110 --no-browser
```

Sign in with `admin` / `admin`. To work on the pages, run `npm run dev` in `web/` beside it. `OPENYUGI_AUTO_UPDATES=off` stops everything the app fetches by itself.

### 6.2. A new feature
1. Data: `src/core/models.py` or a model of its own. Files that older versions wrote must still load. If a file is now written in a way that the version before cannot read, raise `DATA_VERSION` in `src/services/automatic_backup.py`; then a backup is made before the update. `tests/test_old_version.py` tries the way back.
2. What it does: `src/services/`. Not in a route and not in a page.
3. Route: `src/api/routes_<area>.py`, entered in `AREA_ROUTERS` in `routes.py`, with a response model. A `GET` needs the scope `read`, a change `write`. What changes settings, keys, the catalog, updates or downloads needs `dependencies=ADMIN` (`common.py`).
4. After every change to the API: `python -m src.cli openapi > web/openapi.json`, then `npm run api` in `web/`. If that leaves an empty `data/` or a `config.json` in a fresh checkout, delete them.
5. Page: a folder in `web/src/areas/`, registered in `app/router.tsx`.
6. Should assistants be able to do it too? Then a tool in `src/mcp/`.
7. Bring `docs/` up to date in the same change.

### 6.3. Tests
A repair starts with a test that fails.

| What | Command |
| :--- | :--- |
| Python, one part | `python -m pytest tests/test_ledger.py` |
| Python, all | `python -m pytest tests/` |
| Pages | in `web/`: `npm run types`, `npm run lint`, `npm test` |
| Browser, one part | in `web/`: `npm run e2e -- e2e/money --project=chromium-1440` |

* Browser tests need `npx playwright install chromium webkit` once and Python on the path, or its path in `PYTHON`. They use port 8110, or `WEB_TEST_PORT`.
* Pages have to work at 390 and 1440 pixels, in Chromium and WebKit. These four run on GitHub for every pull request.
* Browser tests share one server. Do not leave behind what another test can trip over, such as an order on its way with a card that the scan tests use.
* Python tests run in a temporary folder and have no internet. They must not write into `data/` of the repository.
* Scanner tests need OpenCV. They are skipped where it is missing, on GitHub too (except `test_scanner_doctr.py`, which has a job of its own there). So run `tests/test_scanner_*.py` and `tests/test_scan_*.py` on your computer after a change to the scanner.
* No test may make a sound.

### 6.4. Common traps
* *`ModuleNotFoundError`*: run from the root of the repository, with the environment active.
* *`tests/test_web_contract.py` fails*: the API has changed; make the types anew (6.2).
* *A change has no name in the history*: it ran in a thread without the context; use `io_bound`.
* *The page is right after a reload only*: the change did not tell open pages.
