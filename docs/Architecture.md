# Architecture & Data Model

This guide is the technical deep dive for OpenYuGi: how the application is put together, the rules that keep it consistent, how a collection change flows from click to disk, and how a user's collection is actually modeled on disk.

If you are changing implementation code, read [`AGENTS.md`](../AGENTS.md) as well — it is the authoritative architectural manual for contributors and coding assistants.

## Technology stack

The server is a Python application built with **FastAPI**, **Pydantic**, and local filesystem persistence. The web app is written in **TypeScript** with **React** and talks to the server only through `/api/v1`. There is no SQL or NoSQL database; persistent state lives in ordinary files beneath `data/` (see [Local data, backups, and offline use](../README.md#-local-data-backups-and-offline-use) in the README).

## Repository layout

| Directory | Responsibility |
| --- | --- |
| `src/core/` | Domain models, configuration, persistence, constants, and changelogs; no UI code |
| `src/services/` | Collection mutation, APIs, authentication, pricing, images, imports, storage, and other integrations |
| `src/services/scanner/` | The scanner: finds the card in a picture, reads it and decides which printing it is |
| `src/web/` | The server around the API: application and start steps, sessions, protection against other sites, card pictures, the built web app |
| `web/` | The web app; see [Web app](#web-app) |
| `src/api/` | Authenticated FastAPI request models and `/api/v1` routes |
| `tests/` | Automated test suite |
| `docs/` | Feature guides and screenshots |
| `data/` | Runtime user data and caches; ignored by Git |

## Important implementation rules

1. **Use `CollectionEditor` for card inventory mutations.** It creates and removes parent nodes, merges equivalent entries, generates variant IDs, and performs storage transfers consistently. UI code must not mutate `Collection.cards` directly.
2. **Keep the event loop non-blocking.** Filesystem operations, network calls, and heavy computation must run through `await io_bound(...)` from `src/services/async_utils.py`, an asynchronous client, or a dedicated worker thread.
3. **Deep-copy mutable Pydantic state for snapshots.** Use `model.model_copy(deep=True)` when an undo snapshot or isolated working copy is needed.
4. **Preserve card identity semantics.** Alternate-art IDs need to resolve to their base ID for gameplay ownership and banlist calculations while remaining distinct for collector inventory.
5. **Keep API metadata transient.** A collection stores ownership state, not a duplicate of the full `ApiCard` database.
6. **Background threads report through queued events.** They never touch a request or a connection directly.

7. **Change purchase cost only through `src/core/stack_cost.py`.** Adding, moving, merging and undoing conserve the number of copies and the known cost; an unknown price stays unknown. Copies without a known price leave a stack first.
8. **Take the collection and its file name together, once, before the first `await`.** The user can switch collections while a handler waits.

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
Answer with the new state
```

## Web app

```text
web/src/
  app/      start, menus, addresses, sign-in, error and connection messages
  ui/       every part the pages are made of; the only place with a component library
  styles/   tokens.css holds all colours, sizes and times; nothing else defines values
  api/      schema.d.ts (generated), the typed client, errors, the connection watch
  data/     what is loaded from the server and how it changes
  areas/    one folder per area; each exports its `routes` from index.tsx
web/e2e/    browser tests against the real server with fictional data (WEB_TEST_PORT, 8110 if not set)
```

- An area imports only its own files and those of `ui`, `data` and `api`, never another area or `app`. The linter refuses it, and `scripts/lint-rules.test.mjs` tries every way. The files of an area lie directly in its folder. `app/router.tsx` registers all areas once.
- A style sheet of an area is imported by the page that needs it, and all its classes start with the area's name (`.decks-list`), because all sheets share one page. `scripts/area-styles.test.mjs` checks it. Values come from `tokens.css`.
- An icon only one area needs stands in that area's `icons.ts` as an outline (`"M5 12h14"`) and is passed as `icon` or `name` like the others. `ui/icons.ts` is for icons that several areas use.
- Every page is a file of its own with an exported `Component` and is loaded when it is opened. It starts with `<Page title=...>`, which sets the heading and the browser tab.
- Requests go through `take(api.GET("/api/v1/..."))`. A failure is an `ApiError` with a stable `code`, or a `ConnectionError`; the frame shows lost connections, so pages do not.
- The types come from the server: `web/openapi.json` and `schema.d.ts` are generated and committed. `tests/test_web_contract.py` fails if they are out of date, if a new route has no response model, or if the web app uses one without. Request and response models of an area live in `src/api/models_<area>.py`.
- Never merge `web/openapi.json` or `schema.d.ts` by hand. After a conflict take either side and make them again: `python -m src.cli openapi > web/openapi.json`, then `npm run api` in `web/`.
- Everything in `ui` is shown on `/dev/components`, which exists in the development server and the browser tests but not in the release build.
- Behaviour of menus, windows, sheets, messages, tabs, sliders and search lists comes from Base UI, which only files in `ui` import; moving rows comes from dnd-kit in `ui/dnd`. The look is only in the style sheets.
- `ui/overlays` (menus, windows, messages, tooltips) and the quick search are fetched when the browser has nothing else to do (`app/idle.ts`). If one is needed earlier, it shows a reaction at once and opens when its file is there.
- What is loaded later goes through `loadLater`, the router or `styled` (`ui/styled.ts`), never through a bare `import()` if it brings styles: Safari uses a style sheet that has come only once no other one is on its way, and shows the part without its styles until then.
- `npm run build` fails above three limits (gzip): 130 kB for the first load, 215 kB for the frame including the parts loaded ahead, 110 kB for all of Base UI. They are in `web/scripts/check-size.mjs`; raising one is a decision of its own. `web/scripts/measure-start.mjs` measures the start on a simulated phone.
- Speed with a large collection: `web/e2e/cards/large.spec.ts` opens 10,800 invented copies in five storages and holds each action under a limit. Measured on 29 December 2026 (Chromium and WebKit, 390 to 1440 px, a developer's Mac): open the collection 0.65 to 1.2 s, scroll to the end and back under 0.1 s, search under 0.05 s, open a card 0.13 to 0.35 s, filter window to result 0.4 to 1.05 s, storage page 0.25 to 0.9 s. The limits are 3 s, for the first opening and the storages 6 s, and three times that for WebKit on Linux.
- Tablet width: GitHub runs the frame of the app (`shell.spec.ts`) and the speed test at 820 px too, not the whole suite.
- Of the first load about 100 kB are React, its router and TanStack Query, and 5 kB the style. A module that the frame needs comes whole, so what only pages and windows use stands in a file of its own. The browser tests' build (`--mode e2e`) is about 1 kB larger; the limit is for the release build.
- Room in the first load is scarce. Links are `ui/Link.tsx`, not the router's; requests go through the few lines of `api/client.ts` (openapi-fetch only gives the types); the search and old addresses are fetched when needed or when the browser is quiet (`Shell.tsx`, `useLoadAhead`); so is the sign-in page (`app/signIn.ts`). The parts of the router that nobody uses are left out by a plugin in `web/vite.config.ts`: loaders, actions, fetchers and redirects of React Router do not work here, the app loads and saves with TanStack Query.
- Short messages: `say("3 cards moved", { undo })`. Failures (`{ bad: true }`) are read out at once and stay until closed.
- Work that takes longer than a request is a **job** (`src/services/jobs.py`; its comment shows a handler): it says how far it is, can be paused and stopped, and goes on after a restart. Work with a place of its own to run only reports there with `jobs.follow(...)`. Pages read `useQuery(jobsQuery)` (`data/jobs.ts`), which the live channel keeps up to date, and show a job with `ui/JobStatus`.
- What needs a decision after a start (edits kept from the last run, a backup before the update that failed) stands on Home and System (`app/StartNotes.tsx`).
- Raise `DATA_VERSION` in `src/services/automatic_backup.py` with every change of how files are written that the version before does not know: the first start then makes a backup. `tests/test_old_version.py` checks that the version in `tests/old_version.txt` still reads the data.
- `.github/workflows/web.yml` checks lint, types, tests, the generated API types, sizes and the browser tests in Chromium and WebKit. It needs no secret. Adding a package: `scripts/licences.mjs` stops the build at a licence that nobody has looked at.
- Work beside the requests (scan worker, jobs, news of openings) registers once in `src/services/background.py`; `src/web/app.py` starts it after interrupted operations are finished and stops it in the opposite order.
- The pages may load nothing from other sites and contain no inline scripts or styles; the `Content-Security-Policy` in `src/web/security.py` blocks both.

### Changes

Everything that changes something on the server goes through `useChange` (`data/change.ts`); its comment and *A change that can fail* on `/dev/components?part=saving` show the pattern.

- One change at a time: further presses do nothing while it runs. Each change carries an `Idempotency-Key` (`docs/API.md`), and a key belongs to exactly one input, files included (`data/tries.ts`).
- As long as it is unknown whether a change was saved, its key and its note stay, whatever is sent in between and however often a repeat is refused on the way (session ended, too many requests). They go when the server gives the result for this key.
- If the server cannot say either (`outcome_unknown`), the note asks to look, and offers *Do it again* and *It is saved*.
- `<NotSavedNote change={...} />` stands at the form. It says either *not saved* and why, or that it is not certain, and offers to try again. What was typed stays. If the page is left, the frame says that it may already be saved.
- Query keys are `[area, ...]`; the areas are the type `QueryArea` (`data/keys.ts`), and a key that starts with anything else does not compile. A change names the areas it touches, and the history always belongs to them:

| Change | `refreshes` |
| --- | --- |
| Copies, storages, a scan that is confirmed, an import | `collections`, and `purchases` if it has a cost |
| Decks and their folders | `decks` |
| Purchases, sales, sealed products | `purchases`, `sealed`, and `collections` if cards come in or go out |
| Card and set data, prices | `app` |
| Settings, keys, pictures, background jobs | `settings`, `keys`, `images`, `jobs` |

- When the session ends, the page and its open windows stay as they are and signing in is asked above them (`SignInAgain`). If somebody signs in under another name, or signs out on purpose in any tab, every tab loads the page anew: no data and no typed text of the person before stays (`data/session.ts`).
- The window for signing in again covers the page; it does not lock it. What was already loaded can still be read on that device with developer tools. Signing out removes it.

### A page with data

`areas/cards/CollectionPage.tsx` (a list) and `areas/card/CardPage.tsx` (one thing, with changes) are the pattern for all pages.

- **The title** belongs to `Page`. On a phone the bar at the top shows it, and the heading is only there for screen readers. On a page below the menu (`/cards/1001`, `/decks/...`) the bar has a way back there, without collection and sub-pages; no page builds this itself.
- **Where it starts.** `useOpenLibrary()` gives the catalog joined with the open collection (`library`, `open.file`), its errors and `retry`. A page that only shows or counts what somebody owns uses `useOwnedLibrary()` instead and gets its line in `COUNTS_FROM` (`app/CollectionChooser.tsx`): the bar at the top then offers "All collections" there and, where that makes sense, "No collection". So far that is the Collection; Sets and Decks follow with their pages. With all of them `open.file` is null, because nothing can be changed. If the open collection is deleted, here or elsewhere, the one before it is opened and the page says so; `useOtherCollection(open.file, close)` then closes what was begun for the first one, and whatever takes the open collection without naming it (`replaced`) asks. The page hears of changes made elsewhere by itself; `useLive(topic, ...)` is only for something that is running, such as a job or a scan.
- **Lists that do not come from the library** (purchases, review, history, settings) use `useQuery({ queryKey: ["purchases", ...], queryFn: ({ signal }) => take(api.GET("/api/v1/...", { signal })) })`. The key starts with a `QueryArea` (`data/keys.ts`); news of a change load every query of its area again. Give the rows a key from their own id.
- **Pictures of cards** come from `cardPicture(image)` and are shown by `CardTile`, `Thumb` in a row, or `CardPicture` of the card page. They have a stand-in for a picture that is missing, so there is no `<img>` of your own.
- **Positions are for one drawing only.** Cards, printings and stacks are positions in `library`, and after any change, here or on another device, the same position can be another card. State, keys, addresses and requests keep a name: `cards.id[card]`, `idOfPrinting(library, printing)` (back with `printingWithId`), `entryOf(library, stack)`.
- **Address first.** Search, filters, order, view (`areas/cards/question.ts`) the text of a search field (`useAddressText`) and the open tab (`useAddressTab`) stand in the address, so reload, back and a shared link show the same. Order and view start with the last choice; filters start empty. Going back finds the same place in the list (`VirtualWall` and `VirtualList` need an `id` of their own for it) and puts the focus on the link that was pressed. Links to a card come from `cardAddress`.
- **Loaded ahead.** `Link` loads the file of a page when a finger or the mouse button goes down, or when the mouse rests on it for 80 ms. A page can export `ahead(params, search)` for what it shows first, such as the large picture of a card. The picture of a tile grows into the page if the link has `grows` and the picture there the class `grown`.
- **Loading.** Shapes in the final size (`LoadingWall`, `LoadingRows`, `Bone`), shown after 150 ms and only if there is nothing to show. Old content stays while newer loads, also a whole new catalog: what is typed or chosen on the page is never lost. If something else was opened, it is dimmed until then (`isOld` of `Page`). After 15 s without an answer the shapes offer "Try again". No spinner for a whole page.
- **Empty** (`Empty`) is a sign, one sentence and one main button, and says which of four kinds it is: nothing there yet ("No storage yet", `New storage`), nothing matches (the filters, `Clear filters`), all done ("Nothing to review", `Scan more`), or not loaded ("Your cards could not be loaded. Nothing is lost.", `Try again`).
- **At once, saved behind** only for what is easily put right: a number (`useQuantity`), moving, marking, order, deck changes. If the server refuses, the page goes back to the true state and says why. A number that was typed is saved also when the tab is closed. A refused number is tinted for a moment (`refused` of `Stepper`). While the answer is unknown, the control is locked and nothing is called saved. If it is known that there is no connection, nothing is sent: "No connection. Nothing was changed." `NotSavedNote` stands right below the row. A row with `useQuantity` needs a key that names its stack (without the quantity), and the list keeps it with `useRowsInUse` until its change is finished, also if the stack is gone by then.
- **The summary beside a card** (mouse and keyboard only) comes from `CardSummaries` around the cards. It serves every element inside that has `data-card`, as `CardTile` and `Row` do.
- **Changes of cards** go through `useCollectionChange` with `takeChange` and `response: "summary"`: the answer brings only what changed, and the `undo_id`. `useChange` with `refreshes` is for everything else. What a change is about, such as the file, belongs into its input. A window that saves names where to, and that is fixed when it opens.
- **Windows and menus** close with the back button by themselves (`Dialog`, `MenuButton`); anything else that lies over the page calls `useClosesOnBack`.
- **Waiting for the server** (`busy`) for everything else: adding, scans, imports, purchases, sales, deleting for good.
- **Undo instead of "Are you sure?"** `sayDone(client, "2 copies added", change)` offers it for 8 seconds, which stand still while somebody points at it, has the focus there or types; Ctrl+Z and "Undo last" (`useUndoEntry()`, in the menu "More" of every page that changes something) work after that too. Changes of the same kind (`SameKind`) share one message and one Undo while it is open. The server takes back exactly this change (`POST /undo`, `undo_id` of the change) or refuses. Ask before only what cannot be taken back.
- **Changed elsewhere.** A change of a copy names the quantity that was seen (`entryOf`). If it is another one by now, nothing is changed, the page shows the new state and says "This changed on another device. Now 3 copies."
- **Fields** are checked when they are left (`useField`). Save is never silently grey: `fieldsReady` marks what is missing, names it and goes there. Amounts, days and set codes are typed as people write them: `useAmount`, `useDay` and `useSetCode` hold the text and the value that was read, for the field (`AmountField`, `DateField`, `SetCodeField`) and for Save alike. What can mean two things is asked below the field, never guessed. These readers are for what a person types and sees: `1.500` is 1,500 there, but a list with three decimals means 1.5, so an import always asks for the number format and never uses them on its own. Printing, rarity, edition and price are never filled in by a guess: "Add copy" takes over a printing only if somebody chose exactly that one (`cardAddress(..., "card")` marks the others).

### Data in the browser

Lists, filters, search and totals are worked out in the browser, without a request for every change:

1. `GET /app/manifest` names the current versions. Catalog, prices and vocabulary have their version in the address, so the browser keeps them until they change. `version_changed` means: ask for the manifest again.
2. `data/library.ts` joins them with the collection (`GET /collections/{file}/compact`) into columns; a card, printing or stack is a position in them. Copies unknown to the catalog get rows of their own, so nothing owned is missing.
3. `data/query/evaluate.ts` is the only place that filters, sorts and sums. One physical copy has to pass all copy filters by itself. Pages call `useOpenLibrary()` and `evaluate(library, question)` and never filter on their own.

What a row is, is part of the question (`view`): a card, a printing, or a stack of equal copies (one language, condition, edition and storage). The result has one column each for card, printing, stack, copies and price.

A card the owner has shows the price of the cheapest printing they own among those that pass the filters, with "from" if their prices differ. Only a card without such a copy shows the cheapest printing there is. It is shown, sorted and filtered by this one number. Prices come from `rowPrice(library, result, row)` or `printingPrice(library, printing)`, never from the cents themselves; sums from `result.totals.value`, which also says how much of it is uncertain and how many copies have no price.

How something looks is decided in one place each: prices and sums in `ui/Price.tsx`, language, condition, edition and storage of a copy in `ui/CopyMarks.tsx`, figures and counts in `ui/Figures.tsx`, rarities in `ui/Rarity.tsx`.

A question about a scanned card is `ui/question`, on the page Review and in the window over the scanned cards (`QuestionInWindow`): the same answers, keys and requests, only in another order. That window shows a card as it was when it opened; a later reading of the scanner (`areas/scan/late.ts`) waits there for a press.

Spelling mistakes, names in other languages and card texts are found by the server (`GET /app/search`); these hits come behind the browser's own.

### Price history chart

`ui/chart` draws one printing or product. `model.ts` decides what is shown, `geometry.ts` where, `PriceChart.tsx` draws it as SVG.

- One panel has one currency. US prices show in a panel of their own while there are less than 30 days of European ones, or when chosen.
- A line never bridges more than 14 days. A band means the sources differ; dots mean an uncertain price.
- If it is not confirmed which version a source means, only the range is shown, and comparing is off.
- Percentages start at the first day that has a price above 0 on both sides.

## Authenticated API

The application includes authenticated `/api/v1` endpoints for collection listing and mutation, card and set reference data, imports, changelog access, and API key management. Routes accept the browser session or `Authorization: Bearer <api key>`; keys carry a hierarchical scope (`read` ⊂ `write` ⊂ `admin`) enforced per route by the dependencies in `src/api/auth.py`. The middleware also sets the request-scoped actor (`src/core/actor_context.py`) that services read to attribute changes. Unauthenticated API requests receive HTTP 401 and insufficient scope HTTP 403. OpenAPI docs are served at `/api/docs`. See [REST API](API.md) for keys, scopes, errors and examples.

## Scanner threading model

Recognition runs in a process of its own (`ScanEngine`), which the scan session (`src/services/scan_session.py`) asks from its worker thread. So neither the event loop nor a crash of the text reader stops the server. `src/services/scan_core.py` is the only place that knows the core; the photo scan of the API shares its engine.

See [Card scanning](CardScanning.md) for using it and [Scanner core](ScannerCore.md) for how it decides.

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
