# REST API (`/api/v1`)

OpenYuGi exposes a JSON API under `/api/v1` for scripts, agents and the MCP server. A reference of every route lives at **`/api/docs`** (schema: `/api/openapi.json`); both need a signed-in browser session or any valid API key.

## Authentication

Every `/api/` request is authenticated in one of two ways:

| Method | How | Scope |
| --- | --- | --- |
| Browser session | Sign in through the web app; the session cookie is sent automatically | `admin` (the single local owner) |
| API key | `Authorization: Bearer oyk_<id>_<secret>` | The key's scope |

The pages of the web app contain no data and load without either. Card pictures under `/media/` need one of the two, like the API. If a request carries both a session cookie and a bearer key, the key is used.

### Browser sessions

| Route | Purpose |
| --- | --- |
| `GET /api/v1/session` | `{"signed_in", "username"}`; answers without a session too |
| `POST /api/v1/session` | Sign in with `{"username", "password"}` |
| `DELETE /api/v1/session` | Sign out |
| `GET /api/v1/session/devices`, `DELETE /api/v1/session/devices[/{id}]` | List signed-in devices; end one, or all others |
| `PUT /api/v1/session/account` | Change user name and password; ends every other session |

- The last two rows work only from a signed-in browser. No API key, not even `admin`, can end sessions or change the password.
- With a cookie, every request other than `GET`/`HEAD` needs the header `X-OpenYuGi-Client: web` and, if the browser sends `Origin`, one that matches this server or `OPENYUGI_ALLOWED_ORIGINS`. Otherwise it is refused with `403`. API keys need neither.
- A valid browser session renews on HTTP use, including `GET /api/v1/session`. Its cookie and server record have a rolling 365-day lifetime. The server normally writes at most once an hour. A WebSocket connection alone does not extend it.
- Earlier sessions keep their 90-day limit until their next valid HTTP use. An expired or revoked session stays closed.
- `data/sessions.json` holds the SHA-256 of each token, never the token. It is not part of backups.

### Creating keys

- **Settings → Assistants and API**: enter a name, pick a scope and an optional expiry, click **Create key**. The key is shown **once** in a dialog with a copy button; afterwards only its prefix (`oyk_<id>_…`) is shown. Revoke a key from the same table.
- **CLI** (headless servers; run from the OpenYuGi root directory):

  ```bash
  python -m src.cli api-key create --name mac-agent --scope write --expires-days 90   # prints the key once on stdout
  python -m src.cli api-key list
  python -m src.cli api-key revoke <key-id>
  ```

  `create` prints only the key on stdout (messages go to stderr), so `KEY=$(python -m src.cli api-key create ...)` works. Changes made with the CLI apply to a running server immediately.
- **API** (admin scope): `GET /api/v1/keys`, `POST /api/v1/keys` (`{"name", "scope", "expires_in_days"?}`; the response contains `key` once), `DELETE /api/v1/keys/{id}` (revoke).

### Storage and secrecy

- Keys live in `data/api_keys.json` (`schema_version: 1`, file mode `0600`). Only a per-key random salt and `HMAC-SHA256(salt, key)` are stored — never the key. Verification uses a constant-time comparison.
- Key values are never logged, stored, or shown again after creation. Log lines refer to keys by id and name only.
- Revoked keys stay in the file with `revoked_at` set so history entries can still name them.
- `data/api_keys.json` holds credential material: exclude it, and its lock file `data/.api_keys.json.lock`, from backups and exports, like `config.json` and `data/sessions.json`.
- OpenYuGi does not terminate TLS. Send keys over the network only through an HTTPS reverse proxy.

## Scopes

Scopes are hierarchical: `admin` ⊃ `write` ⊃ `read`.

| Scope | Allows |
| --- | --- |
| `suggest` | Read decks, the card catalog, ban lists, the names of the collections and how many copies are owned and free; send suggestions and proposed decks. Nothing else: the exact list is `_SUGGEST_READS` and `_SUGGEST_SENDS` in `src/api/auth.py` |
| `read` | All `GET` requests, `/api/docs`, `/api/openapi.json` |
| `write` | `read` + mutations of user data (create collections, add/change/remove cards) |
| `admin` | `write` + deleting whole collections, catalog changes (card/set database, imports), backup/restore, settings, API keys |

### Declaring the scope of a route (for contributors)

`src/api/auth.py` provides the dependencies; the middleware has already authenticated the caller and stored a `Principal` on `request.state`.

- **Routes live in one module per area** (`src/api/routes_collections.py`, `routes_decks.py`, `routes_storage.py`, `routes_settings.py`, `routes_db.py` (catalog reads, Yugipedia imports), `routes_catalog.py` (catalog administration: overlay, migration, card/variant/set edits, banlists), `routes_history.py`, ...). Create an area router with `make_router("<tag>")` from `src/api/common.py` and register it in `AREA_ROUTERS` in `src/api/routes.py`, the single registration point; `main.py` and `/api/docs` pick it up from there.
- **Every `/api` route must declare a scope.** `make_router` applies `require_method_scope` (`GET`/`HEAD`/`OPTIONS` need `read`, every other method needs `write`), as does `src.api.auth_routes.router`; a plain `APIRouter` does **not** inherit it.
- The guard test in `tests/test_api_keys.py` walks every registered `/api` route (`unscoped_api_routes(main.app)`) and fails CI if one has no declared scope. It also reports mounted sub-apps and raw Starlette/WebSocket routes under `/api/`: those bypass FastAPI dependencies, so they must enforce scopes themselves and say so with `setattr(app_or_endpoint, SCOPE_MARKER, "<scope>")` from `src/api/auth.py`.
- Fail-closed default: independent of route dependencies, the middleware refuses non-read methods to keys below `write` (403), so a forgotten dependency never lets a `read` key mutate. It cannot infer `admin`, so admin routes must declare it.
- Admin routes add `dependencies=[Depends(require_scope("admin"))]` (`dependencies=ADMIN` from `src/api/common.py`). Use it for catalog, backup, settings and key routes, **including admin `GET`s** that expose sensitive data.
- A handler that needs the caller can take `principal: Principal = Depends(get_principal)`.
- Tests of an isolated router can set `app.dependency_overrides[get_principal] = lambda: Principal(kind="user", name="admin", scope="admin")` (see `tests/test_api_routes.py`). Area modules reach services through `src/api/common.py`, so tests swap them in one place, e.g. `monkeypatch.setattr(common, "persistence", PersistenceManager(...))`.

## Actor context

The middleware sets a request-scoped actor (`src/core/actor_context.py`) that services read with `get_current_actor()`, e.g. for the history log:

| Caller | `Actor` |
| --- | --- |
| Browser session, web app (header `X-OpenYuGi-Client: web`) | `kind="user"`, `name=<username>`, `source="ui"` |
| Browser session without that header | `kind="user"`, `name=<username>`, `source="api"` |
| API key | `kind="api_key"`, `name=<key name>`, `key_id=<id>`, `source="api"` |
| API key with header `X-OpenYuGi-Source: mcp` | as above with `source="mcp"` |
| No HTTP request (CLI, background jobs) | default `kind="user"`, `name="local-user"`, `source="ui"` unless wrapped in `acting_as(...)`. The owner's name is the configured username everywhere; `local-user` is only the fallback, so readers (history log, #569) should show the default UI actor as the configured username. |

For blocking work use the shared helper **`io_bound(func, *args, **kwargs)` from `src/services/async_utils.py`**: it runs `func` in a worker thread with the context variables of the caller, so the request's actor is visible there. API routes (`_io_bound` in `src/api/common.py`) and the services they reach (`ygo_api`, `yugipedia_service`, `banlist_service`, `image_manager`) already use it; new service code must too (`asyncio.to_thread` also copies the context).

## Errors

Every error is JSON with the same form:

```json
{"detail": "The current password is wrong.", "code": "wrong_credentials", "field": "current_password"}
```

- `code` is stable and meant for programs; `detail` is text for people. For a request that fails validation (`422`, `validation_failed`) `detail` is a list of problems, and some routes answer with an object.
- Optional: `field` or `fields` name the inputs at fault, `problems` lists several reasons as sentences, `current` holds the present state after a conflict.

Authentication errors:

| Status | When | `detail` |
| --- | --- | --- |
| 401 | No session and no bearer key (header `WWW-Authenticate: Bearer`) | `Not authenticated` |
| 401 | Unknown, malformed, revoked or expired key | `Invalid API key` |
| 403 | Valid caller, insufficient scope | `Insufficient scope: requires '<scope>'` |
| 429 | An invalid key from a client with 10 failed key attempts within 5 minutes; header `Retry-After` | `Too many failed authentication attempts` |
| 503 | The key store `data/api_keys.json` exists but cannot be read (keys fail closed; nothing is counted against the client, and key creation/revocation is refused until it is fixed or removed) | `API key store unavailable` |

### Rate limiting

- **API keys**: only failed attempts are throttled. A valid key always authenticates, even from a throttled address, so nobody can lock a key holder out by sending bad keys. Guessing is prevented by the key itself (a 256-bit random secret), not by the throttle, which only limits noise and log volume.
- **Sign-in page**: 10 failed attempts per client within 5 minutes block further sign-ins from that client until the window passes, even with the right password (passwords can be weak). The block is per address, so someone on the same network can delay the owner's sign-in for that time.
- Limits are kept in memory per client address and reset on restart.
- **Client address behind a proxy**: uvicorn rewrites the client address from `X-Forwarded-For` when the connection comes from an address in `FORWARDED_ALLOW_IPS` (default `127.0.0.1`). With a reverse proxy on the same host that *appends* the real client address, limits are per real client. A proxy that passes a client-supplied `X-Forwarded-For` through unchanged lets clients choose their own address and evade the limit; configure the proxy to overwrite it. A proxy on another host is not trusted by default, so all its clients share one address; start OpenYuGi with `FORWARDED_ALLOW_IPS=<address of the proxy>` (several with commas) to trust it.

## Routes by area

Scope is `read` for `GET`, `write` for other methods, unless marked **admin**. Collection files are
addressed as `{filename}` (`main.json`); decks as `/decks/{name}?folder=<path>` (`main` is the root,
nested folders as `Tournament/2026`). Every file and folder name is checked against path traversal
(raw, URL-decoded and Unicode-normalized); invalid names give `400`. A deck or deck folder that exists is meant by its
name on the disk, or by one that differs only in case or in how accents are stored; answers have the name on the disk.
New folder names can have letters, digits, spaces, `-` and `_`; other characters are refused, not left out.

**Outdated data (`ETag` / `If-Match`).** Reading a collection returns its revision in the `ETag` header, and so
does every change to its cards, entries or details. Send it back as `If-Match` with a change: if the collection
was changed since by anyone (another client, a page, the scanner), the answer is `412` with the current `ETag`,
and nothing is written. Without `If-Match` a change applies to the current state, as before.

An assistant suggests changes to a deck with `POST /decks/{name}/suggestions` (`write`): `asked`, and up to 10 suggestions with a
`reason` and `changes` (`card_id`, `copies`, `from_section`, `to_section`). The deck stays as it is. A person applies or dismisses each
one (`POST .../{id}/apply|dismiss`) and can take either back (`POST .../{id}/undo`). Applying needs the `revision` of the deck the person sees;
if the deck is not the one the suggestion was made for, the answer is 409 `deck_changed` unless `although_changed` is sent. Suggestions
are kept with the notes and tags of the deck: they follow a new name or folder, deletion and its undo, and the backup, not a copy of
the deck. At most 30 may be open per deck, texts have at most 400 characters and are plain text; the last 20 decisions are kept.
A stop of the server in the middle of applying or undoing leaves the deck and the suggestion as before, or both changed.

A whole new deck is proposed with `POST /deck-proposals` (`write`): `name`, `asked`, `reason`, `main`, `extra`, `side`. It is in no list of
decks before a person makes a deck of it with `POST /deck-proposals/{id}/apply` (`name`, `folder`; it never replaces a deck), or dismisses it
(`.../dismiss`). `.../undo` takes either back; the deck is removed only if its cards and details are as they were, otherwise 409 `deck_changed`.
Undoing the change of the deck itself (`POST /undo`) opens a suggestion or a proposal again too, and undoing that undo applies it again.
Something that was applied or dismissed already answers 409 `already_decided`; trying again cannot help.
At most 10 may be open. `GET /deck-copies?collection=` lists the cards of a collection with the copies no other deck uses (`free`): every saved
deck counts as built, except the one named with `deck`.

Every change of a deck or a deck folder answers with `undo_id` (null: nothing changed). `POST /undo` with it as `operation_id`
takes the whole change back, also much later (the answer's own `operation_id` undoes the undo: the change is made again), or says why not (409); see "Undo of decks" in `docs/History.md`. `last_change` of a
deck is the latest change of its cards, if it still is as that change left it.

Decks have a `revision` in the answer and in `ETag`. `PUT /decks/{name}` with an old one as `If-Match` answers 412 with
the deck as it is now in `current`. Replacing needs `main`, `extra` and `side` (empty lists as `[]`), a new deck at least
one of them. What `GET` answers for a deck can be sent back: its other fields are ignored (`If-Match` alone guards against
overwriting). A field that is not known is refused (422) and nothing is saved.

**What you saw (`expected_quantity`).** Changing one stack does not need the revision of the whole collection. Give the
stack's `expected_quantity`; if it has another number of copies now, nothing is changed and the answer is 409 with
`code: stack_changed` and the stack in `current` (missing: it is gone). In a batch it means the state before the batch. Leave it out when you add copies.

**What you saw (`expected`, `revision`).** `PATCH /db/cards/{id}`, `PATCH /decks/{name}/metadata`, `PATCH /deck-folders` and
`POST /deck-folders/rename` take `expected`: the values you saw, best of the fields you change. If one of them is another by now,
nothing is changed and the answer is 409 with `code: revision_changed` and the present values in `current`. `PUT /banlists/{name}`
takes the `revision` of the list that is replaced in the same way, or `null` for a name that is new. Changes of an import take
`?revision=`; `GET /imports/{id}/rows/{row}` answers with one row and the revision it belongs to. All of it can be left out.

**Short answers (`?response=summary`).** Changes to a collection answer with the whole collection. With this parameter
they answer only with the change: `{file, previous_revision, revision, complete, changed, removed, name, storages,
correlation_id}`. `complete: false` means that too much changed to list it; load the collection again.

**Which data (`X-OpenYuGi-Data`).** Every answer names the data it is about; the name changes when a backup is restored.
If you keep data for longer, send the name back in the same header: a request about replaced data is refused with 409
`data_replaced`, and nothing is saved. Without the header nothing is compared. While OpenYuGi restores and starts again,
it answers 503 `restarting`.

**Sending a change again (`Idempotency-Key`).** Give a change a key of your own (8 to 128 visible characters, new for
every change). If the connection breaks before the answer, send the same request with the same key: it is made once, and
you get the first answer with the header `Idempotency-Replayed: true`. Keys count per user or API key, for 24 hours, also
after a restart. Every answer with this header, `true` or `false`, is the result for the key; one without it (401, 413,
429 ...) was refused before and says nothing about an earlier try, so keep the key. `If-Match` may be a newer one. A refused change (4xx, 502, 503, 507) frees its
key. A 5xx with `X-OpenYuGi-Nothing-Saved: true` changed nothing itself, but says nothing about an earlier try. 507 `not_saved`: the disk is full. The whole body counts, whatever its size, but not the boundary of a form. Special answers:

| Status, `code` | Meaning |
| --- | --- |
| 422 `idempotency_key_reused` | The key was used for another request |
| 409 `outcome_unknown` | The first try ended without a result (the server stopped or failed), or was refused after a part of it was saved. Check before trying with a new key |
| 409 `already_done` | The change was made, but its answer was too large to keep (over 256 kB) |

`/keys` and `/session` ignore the header, because their answers contain secrets.
`/ledger`, `/sealed`, `/openings`, `/imports` and `/undo` keep the key themselves, together with what they save, for good and
for all users: the repeated answer has `"replayed": true` in its body, and the same key for something else gives 409. After
a 5xx send the same request again; it is finished or answered then, never made twice. Only undoing a plain change of a
collection (`file#number`) has no record: a second time it says 409 `already_undone`.

### Collections

- `GET/POST /collections` (`storages_from`: the new one gets the storages of this one as well, without cards)
- `POST /collections/sample` (a new one of random cards; answers its `file`)
- `GET/PATCH /collections/{f}` (name, description)
- `DELETE /collections/{f}` (**admin**; `copies` and `deleted_id`)
- `GET /collections/deleted` (the latest 20 that can come back)
- `POST /collections/deleted/{id}/restore` (**admin**; `{"name"}` for a new name if its own is taken; brings it back unchanged with its undo log, scans and purchases find it again; the latest 20)
- `POST /collections/{f}/rename` (`new_name`, `display_name`; if the server stops in between, its next start completes it)
- `GET /collections/{f}/export` (full JSON, `schema_version: 1`; `download=true` for a file)
- `POST /collections/merge` (`first`, `second`, `name`, `same_storage`, `same_copies`: makes a new one, both old ones stay; answers with `merge_id`)
- `GET /collections/merges` (merges whose old collections are still there; `back`: those that `restore-sources` can bring back after an interruption)
- `POST /collections/merges/{id}/undo`
- `POST /collections/merges/{id}/delete-sources` and `/restore-sources` (**admin**; the two old ones, both or none; their scans and purchases follow the copies)

### Cards and entries

A `set_code` without letters that neither the catalog nor the collection has, but whose sister the catalog lists (`DS11-012`, there `DS11-EN012`), means that sister, written in the language of the copy (`DS11-DE012`). This holds for adding, setting and correcting copies, alone and in a batch; `warnings` says it, also in the summary. If the collection has that sister already, setting is refused (`409`), so that its number is not replaced by mistake. `exact_code: true` stores the code as written. Copies added or set without `image_id` get the picture of the catalog, so that they are one stack with those sent with it; not if the collection has this printing without a picture already, or the catalog does not know the card or is not clear about the artwork. If the collection holds the printing with more than one artwork, setting without `image_id` or `variant_id` is refused (`409`), and the message names them. A printing (`set_code` and `rarity`) that neither the catalog nor the collection has for the card is refused with `422` and `code: unknown_printing`; `current.printings` names the ones the catalog has. Send `not_in_catalog: true` (for a correction inside `printing`) if there is such a card all the same. If the card database cannot be read, the copies are stored and `warnings` says that nobody checked.

- `GET/POST /collections/{f}/cards`
- `GET/PATCH/DELETE /collections/{f}/cards/{card_id}`
- `PATCH /collections/{f}/entries` (`{entry, changes, copies, printing}`: condition, language, edition, storage, position, quantity, purchase price/date, market value; merges into a matching stack; `copies` changes only so many of the stack; `printing` (`set_code`, `rarity`, `image_id`) corrects the printing: cost, dates and links of scans stay, and the purchase in the ledger goes along, for exactly these copies; its `undo_id` then names an operation, not a change of the file. Not in one batch with `set`, `remove` or a new `quantity`)
- `POST /collections/{f}/entries/move` (`{entry, to_storage, to_position, quantity}`)
- One stack holds at most 99,999 copies; a change that would make it larger is refused (`422`), an import says so on the row
- `POST /collections/{f}/batch` (`add`/`set`/`remove`/`edit`/`move`, up to 10,000, all or nothing, one history operation; to change picked copies, one `edit` per stack with `changes`, `copies` for a part of the stack, `expected_quantity` in `entry`, and for another language `printing` with the set code of that language; `new_storage` is made first and undone with it; `of_change`, an earlier `undo_id`: refused with `409` if another collection has the name now)
- `GET /collections/{f}/last-changes` (when each card and printing was changed last)

### Storage

- `GET/POST /collections/{f}/storage`
- `GET/PATCH/DELETE /collections/{f}/storage/{name}` (a rename moves the cards, and the last choices and scanned cards that wait go along; delete unassigns them or `remap_to`; `POST /undo` brings back storage and cards). New names have no `/`; an older name that has one is sent as `%2F`
- `GET/POST /collections/{f}/storage/{name}/image` (JPEG/PNG/GIF/WebP as the multipart field `file` or the raw body, max 10 MB, else `413`; stored under a generated name; the replaced image is deleted). On GET, an existing storage takes precedence, returning its picture or `404` if it has none. If only the longer legacy name exists, for example `Box/image` without `Box`, GET returns that storage with its count as JSON.

### Decks

- `GET /decks` (filters, `collection` for ownership, `*` for all collections together, `summary=true` for what is in each deck)
- `GET /decks/{name}/summary`
- `POST /decks/summary` (cards that need not be saved)
- `GET /decks/{name}/pull-list?collection=`
- `GET /decks/tree` (`problem` on `main`: why notes and tags are missing)
- `POST /decks`
- `POST /decks/import` (`ydk` text or an `https://ygoprodeck.com/deck/...` `url`; redirects only within ygoprodeck.com, page max 2 MB; `?preview=true` saves nothing, `keep_both` saves under a free name)
- `POST /decks/bulk-move`
- `POST /decks/bulk-delete` (**admin**)
- `POST /decks/restore` (brings deleted decks back with folder, notes and tags, unchanged; takes `undo` of the answer to a deletion)
- `GET/PUT /decks/{name}`
- `DELETE /decks/{name}` (**admin**)
- `PATCH /decks/{name}/metadata`
- `POST /decks/{name}/rename|move|duplicate`
- `GET/POST /decks/{name}/suggestions` (see below)
- `GET /decks/{name}/ownership?collection=`
- `GET /decks/{name}/export?format=ydk|csv|json|cardmarket&scope=full|missing&collection=`

### Proposed decks, free copies

- `GET/POST /deck-proposals`
- `POST /deck-proposals/{id}/apply|dismiss|undo`
- `GET /deck-copies?collection=` (see above)

### Deck folders

- `GET/POST/PATCH /deck-folders`
- `POST /deck-folders/rename`
- `DELETE /deck-folders?path=&mode=move_to_main|delete_contents` (**admin**; only decks are moved or deleted: with other files in it the folder stays, and `left` names them; `errors`: decks that stayed, with the reason)

### Settings

**admin** only:

- `GET /settings`
- `PATCH /settings/app`
- `PATCH /settings/scanner`. Only allow-listed, non-secret settings; credentials are never returned or accepted

### Catalog

- `GET /db/cards`
- `GET /db/cards/{id}`
- `GET /db/sets` (`?q=`, `released=yes|announced|unknown`, `kind=`; with the address of the `picture`)
- `GET /db/sets/{code}`
- `GET /db/sets/{code}/products` (its sealed products with the price of today; `{code}` can be the id of a set, or give `?name=` where several sets share a code; `set` says which one was taken, `same_code` which others there are. Only those that surely belong to it, see [Prices.md](Prices.md#sealed-products-of-a-set))
- `POST /db/import/card|set` (**admin**)

### Catalog administration

**admin** for changes:

- overlay (`GET/PUT /db/overlay`, `GET /db/overlay/summary`)
- migration (`GET /db/overlay/migration`, report, run, possible deletions)
- reviewed update (`POST /db/update/check`, `POST /db/update/apply`, `POST /db/update/undo`; reads `GET /db/update`, `GET /db/update/items`: read)
- `POST /db/refresh`
- card/variant/set edits under `/db/cards` and `/db/sets/{prefix}`
- `GET/PUT /banlists`
- `POST /banlists/refresh`. Full table: [Catalog routes](#catalog-card-database-routes)

### History

- `GET /history/events`
- `GET /history/events/{id}`
- `GET /history/totals` (what happened, for people)
- `GET /history`
- `GET /history/status`
- `GET /history/{id}`
- `GET /history/{id}/full` (see `docs/History.md`)
- `POST /history/legacy-import?dry_run=` (**admin**, legacy changelogs into history)

### Scan

- `GET /scan/status`
- `POST /scan`
- `POST /scan/{scan_id}/commit` (see "Photo scan" below)

For developers, **admin**:

- `GET /scan/lab`
- `POST /scan/lab/analyse`
- `POST /scan/lab/labels?card_id=` (keeps the picture with the right answer)
- `POST /scan/lab/benchmark` (a job)
- `POST /scan/lab/index` (a job: reads every card picture as the scanner does; `GET /scan/lab` then names those it cannot use)
- its camera: `/scan/lab/recordings` with `/{id}/chunks` and `/{id}/end`
- `POST /scan/lab/picture`
- `PUT/DELETE /scan/lab/picture/{id}`
- `GET /scan/lab/scanner` has the last decisions about camera pictures, the scanner's log and the limits
- `PUT /scan/lab/limits/{name}` changes one until the app restarts (see `docs/CardScanning.md`)

### Scan session

- `/scan/session`; `DELETE` empties the list and leaves open questions, with `?everything=true` it takes them, cards still being read and waiting pictures too. Saved cards stay in the collection. The answer has the `undo_id` for `POST /scan/session/undo`
- `GET /scan/second-look`: how the small language model for hard cards is doing; `DELETE` switches it off and deletes it. Switched with `second_look` in `PATCH /scan/session`; see `ScannerCore.md`
- `/scan/captures`
- `/scan/items`: the list of the scan page; see `ScanSession.md`

### Review

- `/review/items`
- `/review/groups`
- `/review/batch`: questions about scanned cards; see `ScanSession.md`

### Prices

- `GET /prices/history`
- `GET /prices/latest`
- `POST /prices/points`
- `POST /prices/points/batch`
- imports from files and addresses (see "Prices" below)

### Web app data

Whole tables as columns, for clients that keep a copy:

- `GET /app/manifest` (current versions)
- `GET /app/catalog/{version}/cards`
- `GET /app/catalog/{version}/printings`
- `GET /app/catalog/{version}/texts?language=`
- `GET /app/prices/{version}`
- `GET /app/vocabulary` (names and short forms of rarities, conditions, languages; for a rarity also `badge` and `tiny`, which is what the app shows)
- `GET /collections/{f}/compact` (every stack; send `If-None-Match` to get `304` if nothing changed). An old version answers `404` with code `version_changed`; then ask for the manifest again.
- `GET /app/search?q=` finds cards in spite of typing errors.
- `POST /app/reports` is for the web app only (not an agent tool): what a page saw, for the logs on the server. Known kinds and fields only, at most 50 events in a request and 240 a minute. See [Logs](FAQ_Troubleshooting.md#logs-for-rare-problems). A request may carry `X-OpenYuGi-Request` (8 to 24 letters and digits), which the log writes.
- `GET/PATCH /preferences`: the last choices of the web app; `choices` holds small ones by page and name (`storages.sort`), `null` forgets one. `former_collections` and `replaced_collection` are kept by the server: if the open collection is deleted, the last one before it is open on every device, otherwise the first by name

### Money

- `GET /money/entries`
- `GET/PUT /money/entries/{id}` (`PUT` needs `extras` if the entry has any: 422 that names the list; `[]` empties it)
- `POST /money/entries/{id}/arrived`
- `GET /money/entries/{id}/documents/{number}`
- `GET /money/sale-options` (see "Money" below)

### Exchange rates

- `GET /exchange-rates` (today, by hand, last download)
- `GET /exchange-rates/{currency}?date=`
- `PUT/DELETE /exchange-rates/{currency}/{day}`
- `POST /exchange-rates/{currency}/{day}/undo`
- `POST /exchange-rates/{currency}/{day}/entries` (use it for the saved orders of that day); see [Updates.md](Updates.md#exchange-rates)

### Purchases

- `GET/POST /purchases`
- `GET /purchases/summary`
- `GET /purchases/cards/{card_id}`
- `GET/PUT/DELETE /purchases/{id}` (see "Purchases" below)

### Ledger

- `GET/POST /ledger/transactions`
- `GET/PUT/DELETE /ledger/transactions/{id}` (`PUT` needs `extras` if the transaction has any: 422 that names the list; `[]` empties it)
- `POST /ledger/transactions/{id}/receive`
- `GET /ledger/results`
- `GET /ledger/items/{ref}`
- `POST /ledger/opening-amount`
- `GET /ledger/lots`
- `GET /ledger/balance`
- `GET /ledger/operations`
- `GET /ledger/status`
- `POST /ledger/undo`
- `GET/POST /ledger/repair` (**admin**)
- `POST /ledger/missing/accept` (**admin**; see `docs/Ledger.md`)

### Import drafts

- `GET/POST /imports`
- `GET/PATCH/DELETE /imports/{id}`
- `POST /imports/orders` (an order of any shop, sent by an agent)
- `POST /imports/{id}/dates` (add what a document newly knows to an order that is recorded)
- `GET /imports/{id}/rows`
- `POST /imports/{id}/rows` (something that came in addition)
- `PATCH/DELETE /imports/{id}/rows/{row}`
- `POST /imports/{id}/rows/batch`
- `GET /imports/{id}/rows/{row}/printings`
- `GET /imports/{id}/removals`
- `GET /imports/{id}/open-rows`
- `POST /imports/{id}/commit` (see `docs/ImportTools.md`)

### Undo

- `GET /undo?scope=collection:<file>`, `deck:<folder/name>` or `ledger` (what can be undone, newest first)
- `POST /undo` with `operation_id` or `scope` (the latest). Takes back everything an action changed, or nothing (409)

### Interrupted actions

- `GET /operations/pending`
- `POST /operations/{id}/resolve` with `keep` or `take_back` (see `docs/Ledger.md`)

### Sealed products

- `GET /catalog/products?q=&set=&type=` (finds products in the lists of Cardmarket and TCGplayer; its fields go into `POST /sealed/products`)
- `GET/POST /sealed/products` (`offer`: the cheapest offer where no `price` is known; it is in no sum)
- `GET/PUT/PATCH/DELETE /sealed/products/{id}` (`PUT ?revision=` with the revision you looked at: 409 `revision_changed` if the product changed since, `current` holds it as it is now and in `seen` as you saw it; `PUT` needs `set_codes` and `fixed_cards` if they hold something: 422 that names the list, `[]` empties it; `PATCH`: only the given fields, null empties one)
- `GET/POST/DELETE /sealed/products/{id}/image` (the own picture, sent like that of a storage; undo works; the file of an earlier one stays. The photo of a converted storage becomes it)
- `POST /sealed/products/{id}/stock`
- `POST /sealed/products/{id}/unpack` (case into boxes)
- `GET /sealed/products/{id}/contents-proposal`
- `stored_in` says where the copies are (`null` in a change keeps it, `""` clears it).

Storages of the old type:

- `GET /sealed/old-storages`
- `POST /sealed/old-storages/convert`
- `POST /sealed/old-storages/keep`

### Openings

- `GET/POST /openings`
- `GET/PATCH/DELETE /openings/{id}`
- `POST /openings/suggest`
- `POST /openings/assign`
- `POST /openings/cards/scan` (collection and pack at once)
- `POST /openings/cards/hold`
- `POST /openings/cards/drop`
- `POST /openings/cards/take-out`
- `POST /openings/cards/move`
- `POST /openings/cards/release`
- `PATCH /openings/cards/{pull_id}`
- `GET/PUT /openings/scan-target`
- `PUT /openings/{id}/packs/{n}`
- `POST /openings/{id}/packs/take-out`
- `POST /openings/{id}/packs/put-back`
- `POST /openings/{id}/prices`
- `POST /openings/{id}/contents` (tick cards off; with `into` also into a collection)
- `POST /openings/{id}/finish`
- `POST /openings/{id}/reopen`
- `GET /openings/events/latest` (the latest event)

### Images

- `GET /images/{filename}` (read: one file from `data/images`, name `<digits>[_high].jpg|png` only, else `400`; `404` if missing or not an image; `X-Image-Source` header when the sync knows its source)
- `GET /images/sync` (**admin**: status and last report)
- `POST /images/sync` (**admin**: `{dry_run: true, high_res, max_downloads, max_lookups, yugipedia, konami, wait}`; `202` in the background or the report with `wait`; `409` while one runs)
- `POST /images/sync/cancel` (**admin**)
- `POST /images/sets` (**admin**: `{source}`: `ygoprodeck` for the list of sets and missing set pictures, `yugipedia` for its pictures in their place; `202` with the job). See `docs/Settings.md`, "Card images"
- `GET /images/offline`, `POST /images/offline` (**admin**: how many pictures are missing for offline use, their size and the free space; `POST` loads them, `202` with the job, `409` without enough space; stop with `/jobs/{id}/cancel`)

### Jobs

- `GET /jobs` (what runs in the background, then the last run of each kind: `state`, `step`, `done`, `total`, `counts`)
- `GET /jobs/{id}`
- `POST /jobs/{id}/cancel` (**admin**, like starting updates; 409 `not_cancellable` if the work cannot stop halfway). The topic `jobs` of `/live` sends the same while it runs

### Kept edits

Edits that could not be saved when the app stopped:

- `GET /recovery` (when they were made and which stacks they change)
- `GET /recovery/{name}/file`
- `POST /recovery/{name}/restore` with `{maybe_saved, overwrite}` (409 `maybe_saved` or `save_conflict` asks first)
- `DELETE /recovery/{name}` (**admin**: for good)

### Backup

**admin** only:

- `GET /backup/check?images=true|false` (whether a backup can be made, and what it would leave out)
- `GET /backup/export?images=true|false&photos=true|false&allow_pending_migration=false|true` (zip download; `409` while the catalog migration is not done, unless allowed)
- `POST /backup/restore?mode=replace|merge&dry_run=true|false` (the zip as the body; dry run by default. Otherwise 202: OpenYuGi starts again and restores it then)
- `GET /backup/restored` (how that ended)
- `GET /backup/kept` (the data from before each restore, with its size)
- `DELETE /backup/kept?folder=` (one of them, for good)
- `POST /backup/go-back` with `{folder}` (uses it again, in the same way: 202)
- `GET/POST /backup/automatic` (the one of the last update; `after_update` says that it was made after the new version had started). See `docs/Settings.md`

Every change is recorded in the history with the calling key as actor. A key's mutating request is one history batch: its correlation id is returned in the `X-OpenYuGi-Correlation-Id` response header (a client may propose one in the request header of the same name, 8–64 letters, digits, `-`, `_`; it is accepted only if nobody else used it, also before a restart), so `GET /history?correlation_id=...` finds exactly that call's entries. A change of one collection also answers `X-OpenYuGi-Undo-Id` (percent-encoded), the `operation_id` for `POST /undo`. Conflicts give `409`
(name taken, nothing changed), missing things `404`. Values are checked: `language` is a code the
UI knows (`EN`, `DE`, `FR`, `IT`, `ES`, `PT`, `JP`, `KR`, ...), `purchase_date` an ISO date
(`2026-12-01`) or date-time, and copies can only be added to a storage location that exists;
otherwise `422` with the reason (for a batch, with the name of the card, and the operation in `field`, such as `operations.0`).

CSV exports guard against spreadsheet formula injection: a card name that starts with `=`, `+`, `-`
or `@` gets a leading `'` (so `=HYPERLINK(...)` becomes `'=HYPERLINK(...)`). Strip it if you parse the CSV yourself;
the JSON export is unchanged.

A deck's `PUT` replaces its cards as sent; a page that has the same collection or deck open
merges that change into its next save (see `docs/History.md`, "Concurrent edits").

## Live channel

`/api/v1/live` tells what has just been saved, by anyone. It is a WebSocket: a signed-in page of this server or a key with
`read` may open it. Send what you want to hear about, within 10 seconds; send it again at any time to change it:

```json
{"subscribe": ["collection:main.json", "changes"], "resume": {"server_id": "...", "seq": 41}}
```

Every message is `{seq, topic, type, data}`. The first is `ready`, or `resync` if events are missing since `resume` (the
server was restarted, or you were away for more than 500 events): then load again what you show. `resume` is optional.
`GET /session` gives `live: {server_id, seq}` to a signed-in page: ask for it before loading data, and nothing is missed.

| Topic | `type` and `data` |
| --- | --- |
| `collection:<file>` (`collection` for all) | `changed` with the short answer described above (`previous_revision`, `revision`, `changed`, `removed` ...), `removed`, `renamed` with the new `file` |
| `changes` | `changed` with `areas`: which parts of the app have new data. Many changes at once are one event |
| `openings` | an opened product changed: `OpeningEventOut`, see `docs/Ledger.md` |
| `live` | `ready`, `resync`, `beat` (every 20 seconds while nothing happens); not to be subscribed |

The channel closes with 1008 when the session ends or the key is revoked, 1003 for a message it does not understand,
1012 when the server stops, 1013 when 200 channels are open.

Without WebSockets, `GET /live/poll?after=<seq>&server_id=<id>&topics=<topic>` (repeat `topics`) waits up to 25 seconds
and answers `{server_id, seq, resync, events}`.

## Photo scan

Identify a card from one photo with the recognition of the scan page, then add the chosen printing. The
card on the table and the list of the scan session are left alone.

- `GET /scan/status` (read): `{"available", "missing", "message", "state", "reader"}`. Without OpenCV, or on
  a computer without a text reader (Windows and Linux for now), `POST /scan` answers `503` with the
  reason. Asking for the status starts nothing.
- `POST /scan?rotation=0|90|180|270&max_candidates=5` (write): the photo as the multipart field
  `file`, the raw body (`Content-Type: image/jpeg`), or JSON `{"image_base64": "..."}` (a `data:` URL
  prefix is accepted). JPEG, PNG or WebP, at most 10 MB (`413`; as base64 the request body is capped,
  so about 7.5 MB of image), at most 40 megapixels (`413`; read from the image header before any
  decoding, so a small file that expands to a huge image is refused cheaply) and at least 64 px per
  side (`422`); other types give `415`. One picture is read at a time, shared with the scan page. While
  text recognition gets ready or is paused there is a `503` with `Retry-After`; a scan over 120 s gives `504`.
  The answer has `scan_id`, `card_detected`, `best` and up to `max_candidates` ranked `candidates`, each
  with `rank`, `card_id`, `name`, `set_code`, `rarity`, `image_id`, `variant_id`, `language`,
  `first_edition`, `confidence` and `why` (what was read or matched). `auto_accept` is true only if
  everything about the printing is certain; then there is one candidate. Otherwise `open_questions` names what a
  person has to say (`review_reason` is the first of it), and `language` and `first_edition` are `null`
  if the photo does not show them clearly. `read_code` is a clearly printed set code the catalog does
  not have. `confidence` is 1 if the artwork or the set code confirmed the card and 0.5 if only its name was
  read; it says nothing about the printing. Also `ambiguous`, `seconds`, `photo_stored: false` and
  `expires_in_seconds`. Nothing is added to a collection.
- `POST /scan/{scan_id}/commit` (write): `{"collection": "main.json", "rank": 1, "quantity": 1,
  "condition": "Near Mint", "language": null, "first_edition": null, "storage_location": null}`
  adds that candidate through the same code as `POST /collections/{f}/cards`. Language and edition
  default to what the scan read; if that was `null`, send them, otherwise the answer is `422`. It is recorded in the history as one operation with source `scan`,
  `via: api` and the key as actor. Unknown or expired `scan_id` gives `404`; a `rank` beyond the
  candidates gives `400`; an invalid field (for example `condition`) gives `422` naming it.
  Commits are idempotent per scan: repeating the same request (a retry after a timeout) returns the
  first result with `"already_committed": true` and adds nothing; a different commit for an already
  committed scan gets `409` (scan again to add another copy).

Retention: the photo is never stored or logged. It is decoded in memory and dropped when the scan
ends. (While a multipart request is parsed, the web server may buffer a part over 1 MB in an
anonymous temporary file that is closed and removed with the request; send the raw body or base64
to avoid that.) Only the scan's result (the candidates) is kept, in memory, for 30
minutes (at most 200 scans) so it can be committed, and it is gone on restart.

Limits: the whole card should be visible, and near enough that the set code can be read.


## Own scans

`/card-scans` keeps pictures of the owner's own cards, each with the exact printing it shows and a link to the copy.
The link follows the copy through moves, edits and undo. If nobody can tell any more which copy it is, the link is
dropped and `link_unclear` is set; it is never guessed. `gone_at` is only set when the copies were sold or removed.

A deleted scan can be brought back as long as its files exist. They are removed when 30 days have passed by the calendar
and the app has also run for 30 days since: the clock of a computer can be wrong. Pictures of the old scan page stay.

Known limit: all copies of a stack are sold and new ones are added in the same place in one save, a scan is linked to a
new one, and that save is undone. The scan then stays with the old copies that came back.

## Examples

```bash
export OPENYUGI=http://127.0.0.1:8080
export KEY=oyk_...   # from Settings → Assistants and API or the CLI

# Who am I?
curl -s -H "Authorization: Bearer $KEY" $OPENYUGI/api/v1/auth/me

# Read (read scope)
curl -s -H "Authorization: Bearer $KEY" $OPENYUGI/api/v1/collections
curl -s -H "Authorization: Bearer $KEY" "$OPENYUGI/api/v1/db/cards?name=Blue-Eyes"

# Create a collection and add a card (write scope)
curl -s -X POST -H "Authorization: Bearer $KEY" -H "Content-Type: application/json" \
  -d '{"name": "Binder"}' $OPENYUGI/api/v1/collections
curl -s -X POST -H "Authorization: Bearer $KEY" -H "Content-Type: application/json" \
  -d '{"card_id": 89631139, "set_code": "LOB-EN001", "rarity": "Ultra Rare", "quantity": 1}' \
  $OPENYUGI/api/v1/collections/Binder.json/cards

# Import a card from Yugipedia (admin scope)
curl -s -X POST -H "Authorization: Bearer $KEY" -H "Content-Type: application/json" \
  -d '{"url": "https://yugipedia.com/wiki/Blue-Eyes_White_Dragon"}' $OPENYUGI/api/v1/db/import/card

# Create a deck, then check what is missing from a collection (write / read scope)
curl -s -X POST -H "Authorization: Bearer $KEY" -H "Content-Type: application/json" \
  -d '{"name": "Dragons", "folder": "Tournament/2026", "main": [89631139, 89631139]}' $OPENYUGI/api/v1/decks
curl -s -H "Authorization: Bearer $KEY" \
  "$OPENYUGI/api/v1/decks/Dragons/export?folder=Tournament/2026&format=cardmarket&scope=missing&collection=Binder.json"

# Identify an agent's calls as MCP in the history log
curl -s -H "Authorization: Bearer $KEY" -H "X-OpenYuGi-Source: mcp" $OPENYUGI/api/v1/collections
```

## Catalog (card database) routes

Changes need `admin`; reads need `read`. All take `?language=en` (two letters, default `en`).
Every change is kept in the catalog overlay so it survives database refreshes (see
`docs/Catalog.md`) and is written to the history.

| Method and path | Does |
| --- | --- |
| `GET /api/v1/db/overlay`, `GET /api/v1/db/overlay/summary` | The overlay document (for export/backups) and counts of local edits |
| `PUT /api/v1/db/overlay` | Validate, replace and apply the overlay (e.g. from a backup) |
| `POST /api/v1/db/overlay/last-good` (admin) | Use the last good copy instead of an `overlay.json` that is damaged or lacks own changes; `/keep-file` with `{lost}` uses the file although changes are missing; `/undo` with the answer as the body puts it back |
| `GET /api/v1/db/overlay/migration` | One-time migration status (`pending`, `deferred`, `running`, `done`, `failed`); `good_copy` if `overlay.json` is damaged |
| `GET /api/v1/db/overlay/migration/report` (admin) | What the migration kept, with items to review |
| `GET /api/v1/db/overlay/migration/kept` (admin) | The same by kind, for people: own values beside those of the source, and whether they are still in use |
| `POST /api/v1/db/overlay/migration` | Run the migration now (`503` while upstream is unreachable) |
| `POST /api/v1/db/overlay/migration/possible-deletions` | Apply, dismiss or undo possible deletions from the report (`{"action": "apply", "ids": ["c:123"]}`) |
| `DELETE /api/v1/db/cards/{id}/edits?part=fields` | Forget kept edits of a card (`fields`, `variants` or `all`; `variant_id=` for one variant); the next refresh restores upstream. `400` for custom cards |
| `GET /api/v1/db/update` | Reviewed update: status and the counts of the last dry-run report (read) |
| `POST /api/v1/db/update/check` | Fetch Yugipedia and YGOPRODeck (cached, resumable) and write a dry-run report; changes nothing. `{"languages", "refresh", "max_requests", "released_only", "wait"}`; `409` while one runs. See [Catalog.md](Catalog.md#reviewed-update-yugipedia-and-ygoprodeck) |
| `GET /api/v1/db/update/items` | Report rows: `kind=items` (proposed), `conflicts`, `unreleased`, `local`, `not_importable` (unknown rarity); `category=`, `language=`, `rarity=`, `suspicious=`, `limit`, `offset` (read) |
| `POST /api/v1/db/update/apply` | Apply report items as local catalog edits (overlay, history): `ids`, or `categories`, or the preselected ones; `include_flagged`; `safe_only` (only safe items); default `dry_run: true`. Items changed since the check and unknown rarities are never applied. Returns `undo_id` |
| `POST /api/v1/db/update/undo` | Undo an apply (`{"apply_id"}`, default the last): values back, added cards and printings removed; cards changed since are `kept`. `404` if nothing to undo |
| `GET /api/v1/db/duplicates` | Passcodes listed more than once (`language=`): copies, differences, printings, merged card (read) |
| `POST /api/v1/db/duplicates/merge` | Merge them into one card each (`{"language", "ids", "dry_run"}`, default dry run); see [Catalog.md](Catalog.md#duplicate-passcodes) |
| `POST /api/v1/db/duplicates/undo` | Undo a merge (`{"language", "merge_id"}`, default the last) |
| `POST /api/v1/db/refresh` | Advanced: the old raw download (`{"language": "en"}`), not reviewed; local edits are re-applied; `409` if the overlay file is damaged and has no good copy. Prefer `/db/update` |
| `POST /api/v1/db/cards` | Add a custom card (`name`, `type`, optional `id`, text and stats) |
| `PATCH /api/v1/db/cards/{id}` | Edit card fields (`name`, `desc`, `atk`, `def`, `level`, `archetype`, ...). Send the `undo` of the answer to `POST /api/v1/db/cards/{id}/undo` to take the edit back; `409` if the card was edited again |
| `DELETE /api/v1/db/cards/{id}` | Delete a card (stays deleted after refreshes) |
| `POST /api/v1/db/cards/{id}/variants` | Add a variant (`set_code`, `set_rarity`, optional `set_name`, `image_id`); `409` `code_taken` if `set_name` would be a new set with the code of another one |
| `PATCH /api/v1/db/cards/{id}/variants/{variant_id}` | Edit a variant (`set_code`, `set_rarity`, `image_id`, `cardmarket_url`); `409` if it would duplicate another printing |
| `DELETE /api/v1/db/cards/{id}/variants/{variant_id}` | Delete a variant |
| `PATCH /api/v1/db/sets/{prefix}` | Correct the name or the day of one set (`{"set_name": "Name now", "name": "...", "date": "2002-03-08"}`). `set_name` tells sets with the same prefix apart |
| `POST /api/v1/db/sets/{prefix}/picture` | Another picture for one set: form with `set_name` and `file` or `link` |
| `POST /api/v1/db/sets/{prefix}/rename` | Rename a set prefix (`{"new_prefix": "LOB2"}`); `409` if it would duplicate printings, or with `code_taken` if the new code belongs to another set |
| `POST /api/v1/db/sets/{prefix}/rarities` | Add a rarity to every card of a set (`{"rarity": "Starlight Rare"}`) |
| `DELETE /api/v1/db/sets/{prefix}` | Delete every variant of a set |
| `POST /api/v1/db/import/card`, `POST /api/v1/db/import/set` | Import from Yugipedia (`{"url": ...}`). `warnings` says so if a set is not released yet; its `preview` has `released` |
| `GET /api/v1/banlists`, `GET /api/v1/banlists/{name}` | Banlist names (`?details=true`: with date, kind and size) and one banlist |
| `PUT /api/v1/banlists/{name}` | Create or replace a banlist (`{"cards": {"<id>": "Forbidden"}, "date"?, "type"?, "max_points"?}`). Unknown values and the names of the official lists are refused |
| `POST /api/v1/banlists/refresh` | Download the TCG, OCG, Goat and Genesys banlists again |

```bash
curl -s -X PATCH -H "Authorization: Bearer $ADMIN_KEY" -H "Content-Type: application/json" \
  -d '{"desc": "Corrected text"}' $OPENYUGI/api/v1/db/cards/46986414
```

The full list of routes, request bodies and responses is in `/api/docs`.

## Prices (`/api/v1/prices`)

Price history keeps every price as a point with its **source**, **currency**, **price type** and **date**, optionally narrowed to condition, language and edition. Subjects are a printing (`variant`: `card_id` + `variant_id`), a whole card (`card`), a set product (`set`: `set_code` + `product`, e.g. `booster-box`) or a sealed product (`product`: `name`).

- `GET /prices/history?card_id=…|variant_id=…|set_code=…|product=…` (read): matching series with their points; filter further with `source`, `currency`, `price_type`, `kind`, `since`, `until`.
- `GET /prices/latest?…` (read): the newest point of each matching series.
- `POST /prices/points` (write): one point; invalid points return 422.
- `POST /prices/points/batch` (write): up to 5000 points; invalid ones are listed in `rejected`, the rest are stored.
- `POST /prices/imports` (write): price files as multipart fields `file` (up to 200, 120 MB together): Cardmarket price guides (JSON, CSV), with the product list if you have it, and saved product pages (HTML). Fields `day` (else the date in the file, else today), `overwrite` (default `true`: replace prices of that day), `daily` and `offers` (what to take from product pages). All prices are saved together or none; `left_out_rows` says which rows fit no card.
  Only euros are saved: prices that name another currency are left out, and a file that names none answers `currency_unknown`; ask, then send it again with `currency=EUR`. A date that can be read in two ways, such as 12/01/2026, answers `day_unknown`; send `day`. Product numbers of Cardmarket are matched as the nightly update does. The link of a saved Cardmarket page goes into the card database.
- `POST /prices/imports/address` (write): the same from a public web address (`{"address", "day", "overwrite", "daily", "offers"}`; 60 MB, 60 seconds). Private network addresses are refused, also after a redirect; `site_refused` means that the site does not serve programs: save the page and send the file.
- `POST /prices/imports/pages` (write): load the Cardmarket page of every printing with a link whose price is older than 5 days, one after the other. The answer is a job. A page that is gone or has no price is left out and never ends it; only a site that refuses programs does, and the next run goes on after the last page tried. `GET` (read) says how many links there are, and what became of each page in the last run: `failed`, `loaded` and `fresh`, each with `count` and the first 200 `pages` with the reason.
- `POST /prices/imports/ygoprodeck` (write): record the prices of the card database for a day. Nothing is fetched.
- `GET /prices/imports` (read) and `POST /prices/imports/{id}/undo` (write): the last 10 imports, and putting back the prices from before. Prices that changed again since stay (`kept`); then the import does not count as undone and can be undone again.

Validation: price positive and at most 1,000,000; currency from a fixed list (EUR, USD, GBP, CHF, JPY, …); date not in the future; source is a known source (`manual`, `cardmarket-priceguide`, `cardmarket-chart`, `cardmarket-offer`, `cardmarket-purchase`, `purchase`, `ygoprodeck-cardmarket`, `ygoprodeck-tcgplayer`, `ygoprodeck-setprice`, `legacy-daily`) or `agent:<name>` for agents. A point more than 5× above or below the series' nearest earlier value (or the nearest later one if there is none) is stored with `"flag": "outlier"` and its index is returned in `outliers`. One value is kept per series and timestamp: writing the same date again replaces it.

```bash
# An agent records a price it found (write scope)
curl -s -X POST -H "Authorization: Bearer $KEY" -H "Content-Type: application/json" -d '{
  "subject": {"kind": "variant", "card_id": "89631139", "variant_id": "<variant id>"},
  "source": "agent:price-scout", "currency": "EUR", "price_type": "low", "price": 12.5,
  "observed_at": "2026-12-18", "condition": "Near Mint", "source_url": "https://…"}' \
  $OPENYUGI/api/v1/prices/points
```

The value screens (collection value, card view, dashboard) show the newest **EUR market** value per printing from any market source: Cardmarket price guide and chart, `manual`, `agent:*` points, the legacy daily prices and, on days without another value, the lowest Cardmarket offer. YGOPRODeck's Cardmarket price is card-level: it is stored on the card, never on its printings, and is shown for a printing only when that printing has no EUR market price of its own (the tooltip then says "card-level"). Purchase prices and non-EUR prices never feed them. Hovering a card's Cardmarket price shows its source and date.

Storage: `data/prices/price_history.json`. The legacy `daily_card_pricing.json` and `cardmarket_offers_pricing.json` are imported into it on start (as sources `legacy-daily` and `cardmarket-offer`, EUR) and left on disk unchanged. Each file's hash is kept in `migrated_from`: a legacy file that appears or changes later (for example after copying data from another machine) is imported again, adding only points that are not stored yet. A broken legacy file is logged and skipped.

## Automatic updates (`/api/v1/updates`)

`GET /updates` (read) shows jobs and sources; `PATCH /updates` (admin) sets `enabled`, `catalog` (automatic card database updates), `contact`, `sources` and `thin_prices_after_days`;
`POST /updates/run` (admin) queues `{"jobs": ["prices_cardmarket"]}` or, with `{}`, all jobs; `GET /updates/prices`
(read) lists collected price days, gaps, the space used and the newest exchange rate. Details: [Updates.md](Updates.md).

## Money (`/api/v1/money`)

One list of purchases, sales, expenses and losses, for the web app. Openings are not in it: they move no money.

- `GET /money/entries` (read): newest first; filters `type` (`buy`, `sell`, `expense`, `adjust`), `only` (`not_received`, `unknown`), `platform` ("Card Market", `card-market` and `cardmarket` are one), `from`, `to`, `q`, `seller` (an id from `GET /money/sellers`). `totals` holds one sum per currency over everything that matches, `counts` the open questions. Orders that are only a note or whose import was undone are listed with their `state`, but are in no sum. `stated_difference` is the part of the sums that stands only in totals somebody entered; the results count the lines.
- `GET /money/entries/{id}` (read): one entry by the id of its order or of its transaction. `moments` of a purchase: when it was ordered, paid, sent and arrived, the tracking code, and the days until it was sent (from the payment) and in transit. `null` is not known.
- `PUT /money/entries/{id}?revision=…` (write): replace it, with the day it arrived, all `moments` and the stated total, as one operation. An order without a date counts as soon as it gets one. Every entry has a `revision`, also an order that is only a note; `409 revision_changed` if it is not the current one. It cannot have arrived before it was ordered. An entry needs an item, except an old order that never had one: that can be corrected without, and stays a note.
- `POST /money/entries/{id}/arrived` (write): ordered copies arrived on that day. With `collection` their cards go there too, into the storage the import chose, as one operation with one undo; `goes_into` of the entry names the collection the import meant. Without the field `collection`, `warnings` says that the cards are in none and how to add them; `null` says that they should not be. `POST /ledger/transactions/{id}/receive` puts the cards of an import into its collection by itself.
- `taken_out` of an entry and its lines: copies that arrived by a scan and whose card was then taken out of the collection again. They still count as received, because only the owner knows whether the order was short.
- `GET /money/entries/{id}/documents/{number}` (read): a PDF of the order, always as a download.
- `GET /money/sellers`, `GET /money/sellers/{id}` (read): whom the orders are from: orders, copies, spent per currency, first and last order, the usual days (median, with the number of orders behind it), copies that did not come. Only the name on the order, never an address. `alike` names those whose names differ only in how they are written.
- `POST /money/sellers/join`, `POST /money/sellers/apart` (`{"sellers": [ids]}`) and `POST /money/sellers/{id}/separate` (write): what a person decided about such names. The orders keep the names they have; `POST /ledger/undo` takes it back.
- `POST /money/orders/change` (write): change a purchase after it was placed, with its cards and its money, as one operation with one undo. `order` names it by `number`, `seller` and `date`, or `id`; `changes` is a list of `remove`, `change`, `replace`, `add`, `tip`, `refund` and `other`. Without `token` nothing is saved: `preview` says in words what each change does, or asks `questions` (several orders, lines or printings fit; copies were sold or moved; a deck needs the card). Send the same again with `answers`, and at last with the `token` of the preview; `409` if something is different by then. See [Ledger](Ledger.md#an-order-that-was-changed).
- `GET /money/sale-options` (read): which purchases sold copies can come from, what each choice would earn, and where the copies lie.

Record entries with `POST /ledger/transactions`; delete a purchase with `DELETE /purchases/{id}`, any other entry with `DELETE /ledger/transactions/{id}`.

## Purchases (`/api/v1/purchases`)

- `GET /purchases` (read): orders, newest first, plus totals; filters `platform`, `seller`, `since`, `until` (YYYY-MM-DD; another form is 422), `card_id`, `q`.
- `GET /purchases/summary`, `GET /purchases/{id}`, `GET /purchases/cards/{card_id}?variant_id=…&collection=…` (purchase history and cost basis;
  with `collection` each row has `here`: how many of its copies lie in that collection now, by the rule of `GET /ledger/results`).
- `POST /purchases` (write): record an order. It needs items, an amount (`total`, `shipping` or `fees`), a `seller`, an order number (`external_order_id`) or `notes`; a field that is not known is 422. 409 when the platform's order id was already recorded (`?allow_duplicate=true` overrides; orders whose import was undone are ignored). Card items with a price and an order date also become `purchase` price points. An item's `collection` must name an existing collection (422 otherwise); `condition` and `language` use the collection API's values. Recording an order adds no cards: an item is linked for `remove_cards` only when it is sent with `"added_to_collection": true` (the caller added those cards itself). With an `Idempotency-Key`, repeating the request records it once.
- `PUT /purchases/{id}` (write): replace an order's fields. What `GET`, `POST` or `PUT` answers can be sent back. An order with items, `shipping`, `fees` or an entered `total` needs them again (`[]` or `0` takes them off, `null` the total).
- `DELETE /purchases/{id}?remove_cards=true|false` (write): `remove_cards` is required. `release_sales=true` also deletes an order whose copies were sold: the sales stay, their cost becomes unknown, and copies of it reported missing or lost are forgotten; opened copies still refuse. `true` also removes the cards the order added to its collections; `false` keeps them. Only copies that are certainly of this order are removed: from the storage of the item, or where the history shows they were moved. For an imported order that is where the import, "Arrived" or a scan put them; `removable` of each line of `GET /money/entries/{id}` says how many are looked for, without the sold ones. If copies came to that storage after some had left it, nobody can tell them apart, and they stay. Copies that cannot be found for certain stay and are named in `warnings`. Orders whose import was undone (`"status": "undone"`) never remove cards. The order's purchase price points are removed with it. All of it is one operation: `POST /undo` with the `operation_id` of the answer brings back order, cards (condition, language, edition, price, date, place) and price points. If the same stacks were changed since, the undo answers 409, names the change to undo first, and everything stays as it is. If another price was recorded for the same day, or the order was recorded again since, `warnings` of the undo says so. Accepts `Idempotency-Key`.

The ledger is the only store ([Ledger.md](Ledger.md)): every purchase recorded there is listed here too, with `source: "ledger"` if it did not come through this route. An order without a date or without items is kept as a note and does not count as copies or cost. `unit_price` 0 means "unknown" unless `total` equals the sum of all items, shipping and fees. An order whose copies were sold or opened cannot be deleted (409, nothing is changed) unless `release_sales` says so for the sold ones. Orders of the older file `data/purchases/purchases.json` are listed until they are moved; that file is never written. Order PDFs are in `data/purchases/attachments/`.
