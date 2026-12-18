# Settings

OpenYuGi requires a login before any collection, API, image, debug, or settings route is available. On first run, sign in with username `admin` and password `admin`, then change the default credentials from the dedicated **Settings** page in the sidebar.

## Account Security

- **Username**: Change the single local account name (maximum 64 characters).
- **Current password**: Required before either credential can be changed.
- **New password / confirmation**: Passwords must match and contain at least 4 characters. Leave both blank to keep the current password.
- **Log out**: Ends the current authenticated session. Changing credentials also invalidates other existing sessions.

Passwords are stored as salted scrypt hashes, never plaintext. The credential hash and generated session secret are local files, so deployments should use HTTPS and restrict filesystem access to the OpenYuGi service account. Production deployments should inject a strong `OPENYUGI_STORAGE_SECRET` environment variable and set `OPENYUGI_SECURE_COOKIES=true` when served over HTTPS.

## API Keys

Create named keys that let scripts, agents and the MCP server call the `/api/v1` API without a browser session.

- **Key name**: Describes who uses the key (for example `mac-agent`).
- **Scope**: `read` (GET only), `write` (read + change collections) or `admin` (write + delete whole collections, catalog, backup, settings and keys).
- **Expires**: Never, 30 days, 90 days or 1 year.
- **Create key**: Shows the key **once** with a **Copy** button. Copying happens in the browser inside your click, so it also works over plain HTTP on a LAN address. If a browser still blocks it, the key is left selected for Ctrl+C / Cmd+C or the iOS Copy menu; tapping the field also selects the whole key. Only its prefix (`oyk_<id>_…`) is shown afterwards.
- **Revoke**: Rejects the key immediately; the entry stays in the list as `revoked`.

The table shows each key's prefix, scope, creation, last-used and expiry times. Headless servers can use `python -m src.cli api-key create|list|revoke`. See [REST API](API.md) for details.

## Application

- **Language**: Change the card database language (English, German, French, Italian, Portuguese).
  - *Note*: Changing language requires a database update to fetch localized names.
- **Page Size**: Adjust how many cards appear per page in Deck Builder and Bulk Add.

## Data Management

- **Update Card Database**: Fetches the latest card definitions from the online API (Yu-Gi-Oh! API).
- **Update All Languages**: Updates databases for all supported languages in one go.
- **Download Images**:
  - **Low Res**: Essential for the Collection view and Scanner matching. Recommended to run this once.
  - **High Res**: Downloads high-quality artwork. Warning: Uses significant disk space.
- **Generate Sample Collection**: Creates a dummy collection with random cards for testing purposes.

## Backup & restore

- **Download backup**: one zip with `manifest.json` (format version, app version, every file with
  size and sha256, counts per entity) and everything under `data/`: collections and storage
  photos, decks and folders, card databases and `overlay.json`, prices, banlists, sets, flags,
  scans, history and legacy changelogs. Card images are optional (on by default). Never included:
  `config.json`, `data/.storage_secret`, `data/api_keys.json` and its lock, `.nicegui/`,
  `data/backups/` and the local overlay safety copies (`overlay.last-good.json`, `db/pre_overlay/`).
  When the catalog overlay exists, export waits until its migration is `done` for every language,
  unless `allow_pending_migration` is set (see `docs/Catalog.md`, "Small servers"): the restored
  instance then runs the migration itself.
- **Restore**: choose a bundle; it is fully verified (manifest, sizes, checksums, no unsafe or
  secret paths) and a preview compares counts before anything changes. *Replace everything* swaps
  in the bundle and keeps the old data as `data.pre-restore-<time>/` (local secrets, sessions and,
  for a bundle without images, the image cache are kept). *Only add missing files* never overwrites.
  Restart OpenYuGi afterwards.
- API (admin key): `GET /api/v1/backup/export?images=true|false&allow_pending_migration=false|true`,
  `POST /api/v1/backup/restore?mode=replace|merge&dry_run=true|false` with the zip as the body.
- CLI: `python -m src.cli backup export [--output FILE] [--no-images] [--allow-pending-migration]`, `backup verify FILE`,
  `backup restore FILE [--mode merge] [--yes]` (a dry run without `--yes`; stop the server first).
