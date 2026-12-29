# Settings

OpenYuGi requires a login before any collection, API, image, debug, or settings route is available. On first run, sign in with username `admin` and password `admin`, then choose your own; **System → Settings** changes them later.

## Account

- **Username**: Change the single local account name (maximum 64 characters).
- **Current password**: Required before either credential can be changed.
- **New password / confirmation**: Passwords must match and contain at least 8 characters. Leave both blank to keep the current password.
- **Log out**: Ends the current authenticated session. Changing credentials also invalidates other existing sessions.

OpenYuGi remembers this browser for up to 365 days since its last use. A visible tab checks in every hour,
even while you are reading. You can close the page or restart OpenYuGi and return in the same browser
profile at the same address and port. Clearing cookies, private browsing or a browser that limits cookie
storage can require a new sign-in sooner. Log out on a shared device.

Passwords are stored as salted scrypt hashes, never plaintext. The credential hash and the list of sessions are local files, so deployments should use HTTPS and restrict filesystem access to the OpenYuGi service account. Set `OPENYUGI_SECURE_COOKIES=true` when served over HTTPS.

## Assistants and API

Create named keys that let scripts, agents and the MCP server call the `/api/v1` API without a browser session.

- **Key name**: Describes who uses the key (for example `mac-agent`).
- **Scope**: `suggest` (read and suggest only: decks, cards and how many you own; it can send suggestions and proposed decks and change nothing), `read` (GET only), `write` (read + change collections) or `admin` (write + delete whole collections, catalog, backup, settings and keys).
- **Expires**: Never, 30 days, 90 days or 1 year.
- **Create key**: Shows the key **once** with a **Copy** button. Copying happens in the browser inside your click, so it also works over plain HTTP on a LAN address. If a browser still blocks it, the key is left selected for Ctrl+C / Cmd+C or the iOS Copy menu; tapping the field also selects the whole key. Only its prefix (`oyk_<id>_…`) is shown afterwards.
- **Revoke**: Rejects the key immediately; the entry stays in the list as `revoked`.

The table shows each key's prefix, scope, creation, last-used and expiry times. Headless servers can use `python -m src.cli api-key create|list|revoke`. See [REST API](API.md) for details.

## General

- **Language of card texts**: English, German, French, Italian or Portuguese. It takes effect at once. If the card
  database of that language is not here yet, the page says so and **Download** fetches it. Names in lists stay English.
- **Cardmadillo**: whether the mascot walks across the start page now and then.
- **Scan lab**: single pictures through the scanner, step by step.

Lists load on while you scroll, so there is no page size to set any more. `deck_builder_page_size` and
`bulk_add_page_size` stay in the API for programs that use them.

## Performance

**Low Memory mode** (Auto, On, Off), and what was found about memory and CPUs. See [Memory.md](Memory.md).

## Card images

**System → Updates** fetches pictures by itself. **Updates → Offline use** loads all of them in one go (see [Updates.md](Updates.md)). **Updates → Do it by hand → Card pictures** has two buttons, described below. File names stay as they were: `data/images/<image id>.jpg` (lists and grids) and
`data/images/<image id>_high.jpg` (detail views, with **Large ones too**).

- **Only look** reports, for every image id the catalog (all languages) and the
  collections use, where its picture comes from and what is missing, without downloading images.
- **Download missing** fetches only missing or broken files (a file is kept when it is a
  complete JPEG/PNG/WebP/GIF; empty, truncated or HTML files are replaced). Valid files are never
  overwritten, and nothing is ever deleted.

Sources, in this order:

1. **YGOPRODeck** for every artwork in the catalog (`card_images`, alternate artworks by their own id;
   small and large from `cards_small/` and `cards/`).
2. For printing-specific art versions (image ids only printings or collection entries use, and cards
   without any artwork): the passcode's Konami id (YGOPRODeck `misc=yes`), the printing's art id from
   the Konami print rows an earlier version stored (the app does not read Konami's card pages any more), and that art's picture from the **YGOResources** `manifest.json` (`bestTCG`, else
   `bestArt`). The art id is used only when it is certain: the printing has one art, or the printing
   lists the passcode's own image (Konami art 1) next to exactly one other id and Konami has exactly
   two arts for it. Otherwise the image is listed as ambiguous, never guessed.
3. A **Yugipedia** file for the printing (`Name-SET-REGION-RARITY-EDITION[-AA].png`, MediaWiki API with
   `maxlag=5`), then the YGOPRODeck image by passcode for a card without artwork.

**Art per printing.** For every card with more than one artwork (in the catalog or in YGOResources),
each printing that shows a catalog artwork is checked against the art Konami lists for its set code
and rarity (Konami art 1 is the passcode's image). A printing counts as resolved only when its art is
confirmed. Otherwise it is reported as:

- `art_mismatch`: Konami lists another art (with that art's YGOResources image);
- `ambiguous`: several arts and no way to tell which one this variant is;
- `unverified`: it shows a YGOPRODeck alternate id, and no source says which Konami art that is;
- `unmatched`: no Konami row for the set code and rarity (unmapped rarities are counted in
  `art_check.unmatched_rarities`);
- `pending`: the card's Konami id has not been looked up yet. Without stored print rows a printing is
  `unverified`.

Rarity names are matched by name, then by Konami's spelling (for example `Gold Secret Rare` is
`Gold Secret`, DUSA's `Ultra Rare` is `Ultra Rare (Duelist Saga Version)`, `Ghost/Gold Rare` is
`Ghost Rare`), then by set code alone when all its rows have one art. The catalog's image ids are not
changed: the art id per printing is recorded in `data/image_sources.json` (`printings`).

**Showing the confirmed art.** A printing whose confirmed Konami art is not the catalog image's art
gets that art's own file, `data/images/<1000000000 + Konami id × 100 + art>.jpg` (stable,
never a passcode or an app-made id). The views (collection, DB editor) show it for that printing
through `image_sync.display_image_id`; the catalog and collections are not changed.

**Not in Konami's list.** Where stored Konami rows do not have a printing of a card with several artworks, and the
catalog shows the card's default art for it, the sync takes Yugipedia's picture of that printing if Yugipedia has exactly
one (an image id from 2,000,000,000 on). The report lists these under `printings_yugipedia`.

**Replacing.** A valid file is replaced only when the sync wrote it for another Konami art than the
one now confirmed (a changed URL or host alone only updates the record); the old file is kept in
`data/images/.replaced/`. The dry
run lists these under `would_replace`. Files the sync did not write, and image ids with an
`art_overrides` entry, are never replaced.

The views' on-demand downloads (collection, deck builder, bulk add, browse sets and others) use the
same fetcher and checks: User-Agent, per-host limits, complete-image check, JPEG on disk, and no
overwriting of valid files.

The report lists per source the image ids and printings, and `missing` (with the reason),
`ambiguous`, `pending` (not looked up yet: run the check again) and `local_only` files: files no
source has, such as uploaded artworks (kept; copy them from another install with
`GET /api/v1/images/{filename}` or the MCP tool `images_get`).

`data/image_sources.json` records per file its source, URL, Yugipedia or Konami page and attribution
(shown under the image in the card detail view), and caches the lookups: passcodes to Konami ids,
Konami print rows an earlier version read, Yugipedia answers, and the art id per printing
(`printings`). `art_overrides` (`{"<image id>": <Konami art id>}`) sets an art by hand; the sync uses
it and never changes it. The YGOResources manifest is cached slimmed down in
`data/image_cache/ygoresources_manifest.json` (refreshed after 30 days); image paths are only taken
from it, and images are fetched one at a time when needed.

Politeness: the User-Agent names OpenYuGi (set your own with `OPENYUGI_IMAGE_SYNC_USER_AGENT` or
`image_sync_user_agent` in `config.json`; it always starts with `OpenYuGi`); per host at most 4
parallel requests to YGOPRODeck, 2 to YGOResources and 1 to Yugipedia (one per second). `429`/`5xx` and MediaWiki `maxlag` are retried with
backoff, honouring `Retry-After`. The sync is resumable: stop it any time; the next run skips
finished files and cached lookups. `OPENYUGI_IMAGE_SYNC_MAX_LOOKUPS` limits the network lookups per
run (`0`: cached answers only); the rest are reported as pending. API and MCP: `POST /api/v1/images/sync` (`dry_run`, `high_res`,
`max_downloads`, `max_lookups`, `wait`), `GET /api/v1/images/sync`, `POST /api/v1/images/sync/cancel`
(admin); MCP `images_sync`, `images_sync_status`, `images_get`.

**Pictures of sets.** Every set shows the first of these that there is: the picture somebody chose for it, its own from Yugipedia or
YGOPRODeck, that of the set it is a part of (the booster for its Sneak Peek card or special edition), or a cover drawn from its rarest cards.

- On Yugipedia the app takes the picture of the set's article, and another file of it if that one is a logo, a poster or from another
  language. It goes by the names of the files, so new sets need no list. The few exceptions are in
  `src/services/set_picture_choice.py`, as names of files; no picture comes with the app.
- An empty border goes, a plain white background becomes transparent, and of several packs side by side one stays. If the edges are not
  certain, the picture stays whole.
- Every day up to 60 sets get theirs, first those that somebody has looked at. A set without a picture is looked for again after three
  weeks. An old picture stays until the new one is there. **Use Yugipedia's** under System → Updates loads all of them in one go.

## Backup & restore

- **Download backup**: one zip with `manifest.json` (format version, app version, every file with
  size and sha256, counts per entity) and everything under `data/`: collections and storage
  photos, decks and folders, card databases and `overlay.json`, prices, banlists, sets with
  what is known about their pictures (`sets/pictures.json`, at home `data/sources/set_pictures.json`), flags,
  scans, the photos of scanned cards that wait for a look (they can show what is around the card; untick them to leave them out), history and legacy changelogs. Card images are optional (on by default). Never included:
  `config.json`, `data/sessions.json`, `data/api_keys.json` and its lock, `data/.storage_secret` and
  `.nicegui/` of earlier versions,
  `data/backups/` and the local overlay safety copies (`overlay.last-good*.json`, `db/pre_overlay/`).
  Only while own card changes are missing in `overlay.json` or it is damaged, the good copy goes along as
  `db/overlay.missing.json`: after a restore the same question is asked again, with both choices. "Only add missing
  files" takes it only if there are no own card changes here.
  When the catalog overlay exists, export waits until its migration is `done` for every language,
  unless `allow_pending_migration` is set (see `docs/Catalog.md`, "Small servers"): the restored
  instance then runs the migration itself.
  The card database, collections, their changelogs, purchases, imports, stored prices and decks are copied at one moment, so a change is in
  the bundle completely or not at all. An automatic catalog update, the repair of old entries and their undo are finished
  first (the backup waits up to two minutes) and wait while a backup copies; pictures follow afterwards. Decks that another
  OpenYuGi process changes meanwhile (a backup from the command line while the server runs) are copied again until nothing
  has changed; if that never happens, no backup is made and the message says so. A file whose name no restore would accept
  (for example with a backslash) is left out; the page, the CLI, the history and `left_out` in the manifest name it.
- **Automatic backup**: the first start of a version that changes how data is stored makes a backup before anything
  is changed: `data/backups/openyugi-before-update-v2-<time>.zip` (`v2`: the version of the data), without card images.
  The pages open when it is finished, which can take minutes with a few GB; the console says so, with the size. It is checked before it counts.
  If it fails (for example a full disk), OpenYuGi starts all the same and Home says so, with "Try again". A backup made
  then, or whenever somebody asks for one, is called `openyugi-after-update-v2-<time>.zip`, because the new version may
  have changed the data already. The last three stay, and those from before an update until there is one from before
  the present update; other files in that folder are never touched. API (admin): `GET` and `POST /api/v1/backup/automatic`.
  *Limit*: there is one such backup per version of the data. If you go back to an older OpenYuGi and forward again, no
  second one is made, so download a backup yourself before you go forward. If the disk was completely full at the
  first start, there was no backup folder yet, and OpenYuGi is started again before anybody opened a page, the later
  backup is still called "before".
- **Old change logs**: takes the change logs of versions before the history into the history. The files stay, and doing it
  twice adds nothing twice.
- **Restore**: choose a bundle; it is fully verified (manifest, sizes, checksums, no unsafe or
  secret paths) and a preview compares counts before anything changes. *Replace everything* swaps
  in the bundle and keeps the old data as `data.pre-restore-<time>/` (local secrets, sessions and,
  for a bundle without images, the image cache are kept). *Only add missing files* never overwrites.
  OpenYuGi then finishes the changes that are being made, refuses all others, starts again by itself and restores the
  backup before it reads any data. Every open page is loaded again, on every device, and cannot save anything about the
  old data. While the backup is restored, every page says "Restoring, please wait" and how far it is. If restoring fails,
  everything stays as it was and this page says why. Only one process restores at a time: a second start waits until
  the first one is gone. A restore that was stopped at any moment, also by a power cut, is finished by the next start; the
  data is then all from before or all from the backup, never a mixture (*Only add missing files* adds the rest).
  **Go back to the data from before**, beside the result, swaps the two again in the same way, as often as you like: the
  data you leave is kept in a folder each time. Sessions, keys, pictures and prices recorded meanwhile stay.
  *Data from before* lists every such folder with its time and size. Each is a whole copy of the data, without the card
  pictures if the backup had none, so they add up: with a large collection several hundred MB each. Any of them can be
  used again or deleted there, one at a time and after a question. OpenYuGi never deletes one by itself.
  If a restore stands still for five minutes, the page names the process to end; the next start goes on with it.
  If `data/` is a volume of its own, as with Docker, the old data is kept inside it, in `data/.restore/before-<time>/`.
  On Windows the restart is not tested.
- API (admin key): `GET /api/v1/backup/check?images=true|false` (whether one can be made, and what it would leave out),
  `GET /api/v1/backup/export?images=true|false&photos=true|false&allow_pending_migration=false|true`,
  `POST /api/v1/backup/restore?mode=replace|merge&dry_run=true|false` with the zip as the body
  (without a dry run: 202, and `GET /api/v1/backup/restored` has the result after the restart),
  `GET /api/v1/backup/kept` and `DELETE /api/v1/backup/kept?folder=` (the data from before), `POST /api/v1/backup/go-back`.
- CLI: `python -m src.cli backup export [--output FILE] [--no-images] [--no-photos] [--allow-pending-migration]`, `backup verify FILE`,
  `backup restore FILE [--mode merge] [--yes]` (a dry run without `--yes`; stop the server first. One that runs
  notices it with the next request and starts again; edits it had not saved are offered on Home).

## Coming from a version before the web app

The first start takes over your last choices, once. A choice made in the new app always wins, also one you removed there.
The old files stay as they are.

| Old setting | What happens |
| --- | --- |
| **`data/ui_state.json`** | |
| Last collection (`collection_selected_file`, `last_collection`, `bulk_selected_collection`, `storage_selected_file`, `deck_builder_last_collection`, `import_last_collection`) | Taken over. There is one open collection now; the first of these that still exists counts |
| New cards on Bulk Add: language, condition, 1st edition, storage | Taken over for Add or remove. If no language was chosen, the language of the card database counts, as before |
| Collection: only owned, cards or printings, pictures or list, order | Taken over |
| Order on Bulk Add (both sides), in a storage, of the storages, in the deck search | Taken over. "Newest" was the newest card, now "Release date" |
| Card editor: order, pictures or list | Taken over for the printings in the card catalog |
| Decks: last deck, ban list, only owned | Taken over. "No ban list" is the start anyway |
| Scan: collection, language, condition, storage, slots, hands-free, sound; what "Update" changes | Taken over |
| Scan: 1st edition for new cards (`scan_default_first`) | **Not taken over.** Edition is read or asked now; say it once in the scan settings for the cards that lie there |
| Scan: order of the list | Not taken over. Each browser remembers it for itself |
| Bulk Add: what "Update" changes (`bulk_update_apply_*`) | Not taken over. The new window begins with "leave as it is", so no old choice changes many cards by accident |
| **`config.json`** | |
| Name, password, language of the card database | Still used from the same file |
| Cards per page (Bulk Add, Deck Builder) | No meaning any more; there are no pages |
| Which totals the collection shows, price preview | Not taken over. The totals fold open, and prices have one switch: the eye on the page of the cards |
| Theme | Had no effect before either |
| **`data/scanner_config.json`** | |
| Rotation, how long the result shows, keep card pictures | Taken over. 1000 ms counts as not chosen |
| Keep whole camera pictures (`save_raw_scan`) | Not taken over. Hands-free scanning never kept them, and they show your table, also in backups. Switch it on in the scan settings |
| Text readers, preprocessing, art matching and its thresholds, ambiguity threshold | No meaning any more; the new scanner decides by itself |
| **Keys, sessions** | API keys stay. Everybody signs in once more |
