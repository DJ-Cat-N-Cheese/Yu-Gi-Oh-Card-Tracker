# 🎴 OpenYuGi

**OpenYuGi is a local-first Yu-Gi-Oh! collection manager, deck builder, and card-scanning application.** It runs as a web app on your own computer and stores your collection in readable files under `data/` — no hosted account, no external database, no cloud service holding your inventory hostage.

It is built for both **players** and **collectors**. Player-oriented views consolidate alternate printings so you can instantly answer *"do I own three copies?"*, while collector-oriented views preserve the exact set, rarity, artwork, condition, language, edition, value, and physical storage location of every single copy. 🗃️

> 🔐 **Default login:** `admin` / `admin`
> Change these credentials in **Settings → Account** immediately after your first login — especially if OpenYuGi is reachable by any other device on your network.

![Cards in OpenYuGi](docs/images/cards.jpg)

## Contents

- [✨ Highlights](#-highlights)
- [🚀 Quick start](#-quick-start)
- [🧭 First-run setup](#-first-run-setup)
- [🖥️ Using the application](#️-using-the-application)
- [📷 The card scanner](#-the-card-scanner)
- [💾 Local data, backups, and offline use](#-local-data-backups-and-offline-use)
- [🤖 Agents (MCP server)](#-agents-mcp-server)
- [🔒 Configuration and security](#-configuration-and-security)
- [🏗️ Architecture](#️-architecture)
- [🛠️ Development](#️-development)
- [🩹 Troubleshooting](#-troubleshooting)
- [📚 Documentation index](#-documentation-index)
- [⚖️ License and legal notice](#️-license-and-legal-notice)

## ✨ Highlights

- 🗃️ **Cards**: every copy with its set code, rarity, artwork, condition, language, edition, price and place. Look at cards or at exact printings, search, filter, and change many at once.
- 📦 **Storage**: your real boxes and binders, with pages and slots. Drag cards from slot to slot.
- 🎁 **Sealed**: displays, packs and decks. Open one pack by pack while you scan, and see whether it was worth it.
- 💶 **Money**: what you paid and sold, and what is left of it. Every order with its seller, and when it was bought, sent and arrived. What the seller changed, a tip or a refund can be entered later. Other currencies are converted at the rate of the day.
- 🔍 **Sets**: how much of each set you have and what is missing.
- 🃏 **Decks**: build, check against ban lists (TCG, OCG, Goat, Genesys and your own), see what you own, draw test hands and playtest. Import and export `.ydk`, CSV, JSON and Cardmarket wants lists.
- 📷 **Scan**: card after card with the camera. Every card gets its line in the list: what is certain is ready to save, the rest is asked. Everything is recognised on your own computer.
- 📥 **Import**: Cardmarket orders (PDF, read without AI), tables, lists and backups. An assistant can enter orders from other shops. You see what happens before anything is saved.
- 📈 **Prices**: fetched every night in the background, with a history.
- ↩️ **History**: every change, who made it, and undo.
- 🤖 **Assistants**: an API and an MCP server with keys that can do only what you allow.
- 📱 It works on a computer, a tablet and a phone.

## 🚀 Quick start

### Requirements

- **Python 3.11.** The app does not start with 3.10. Every build and test runs with 3.11.
- **Git.**
- **A modern browser.**
- **An internet connection** for the initial card database download, image downloads, banlist refreshes, pricing data, and Yugipedia imports.
- **Additional disk space** if you download the full image cache, especially high-resolution images.

The scanner dependencies are included in `requirements.txt`. No graphics card is needed. On a Mac, macOS itself reads the text, and accurately only with 18 GB of free disk space. Windows and Linux use docTR, which is slower and downloads 165 MB with the first scan. Tesseract is **not** used.

> 🐣 New to Python or the command line? The [Cross-Platform Beginner Tutorial](docs/Cross%E2%80%91Platform%20Beginner%20Tutorial%20to%20Run%20Yu%E2%80%91Gi%E2%80%91Oh%E2%80%91Card%E2%80%91Tracker%20on%20Windows%2C%20macOS%2C%20and%20Ubuntu%20Using%20Conda.md) walks through a full Conda setup on Windows, macOS, and Ubuntu step by step, and there is a printable [beginner guide](docs/openyugi_beginner_guide.pdf) too. Its pictures show the app before December 2026.

### 1. Clone the repository

```bash
git clone https://github.com/DJ-Cat-N-Cheese/Yu-Gi-Oh-Card-Tracker.git
cd Yu-Gi-Oh-Card-Tracker
```

### 2. Create an isolated environment

Using Python's built-in virtual environment support:

```bash
python -m venv venv
```

Activate it on Linux or macOS:

```bash
source venv/bin/activate
```

Activate it in Windows PowerShell:

```powershell
.\venv\Scripts\Activate.ps1
```

Prefer Conda? That works too:

```bash
conda create -n openyugi python=3.11 -y
conda activate openyugi
```

### 3. Install dependencies

```bash
python -m pip install --upgrade pip
python -m pip install -r requirements.txt
```

Torch and OpenCV make this a relatively large environment, so a longer install time and download size are normal. ☕

### 4. Run OpenYuGi

Run the application from the repository root so its relative data paths resolve correctly:

```bash
python main.py
```

`--host`, `--port` (or `OPENYUGI_HOST`, `OPENYUGI_PORT`) change the address; the default is `0.0.0.0:8080`, reachable from your home network. `--no-browser` keeps the browser closed. OpenYuGi normally opens it by itself. Otherwise, visit <http://localhost:8080>, sign in with `admin` / `admin`, and choose your own password when OpenYuGi asks for it. Stop the server with `Ctrl+C` in the terminal. It first finishes changes that are still being saved, and says so in the log; a second `Ctrl+C` stops it at once and names what is lost. Services and containers end it by force after a time of their own (systemd 90 seconds, Docker 10 seconds); allow it more, with `TimeoutStopSec=300` or `docker run --stop-timeout 300`.

### Updating

Stop OpenYuGi with `Ctrl+C`, then run in its folder, with the environment active:

```bash
git pull
python -m pip install -r requirements.txt
```

Then start it again. Your data stays in `data/`; see [Backing up](#-backing-up).

**Before you go back to an earlier version**, undo the card database corrections you may want to undo (they are called repairs): an earlier version cannot do that for a newer one's, and may say it did while your collection stays corrected. Otherwise restore the backup from before the update.

### Updating from a version before December 2026

1. Stop OpenYuGi and **copy `data/` and `config.json`** to another disk. That is your way back.
2. Get the new version, and run `python -m pip install -r requirements.txt` again with Python 3.11. There are no ready-made builds of the new version for now, so run it from the source.
3. Start it. Before anything is changed, OpenYuGi makes a backup in `data/backups/` by itself. With a few GB this takes minutes, and the pages open only afterwards; the console says so. Please do not stop it.

- Everybody signs in once more. Collections, decks and API keys stay as they are. Your last choices are taken over, once; [Settings](docs/Settings.md#coming-from-a-version-before-the-web-app) lists which.
- A start script of your own that uses NiceGUI no longer works. Start `main.py`; `--host`, `--port` and `--no-browser` do the rest.
- Old addresses such as `/collection` or `/bulk_add` lead to the new pages.
- **Going back** needs that copy. An older version cannot read purchases and sales that the new one has saved. Stop OpenYuGi, put the old version with its packages back, and your copy in the place of `data/` and `config.json`. What you entered since is not in it. If you have no copy, unpack the backup in `data/backups/` over the present `data/` and keep `config.json`. Do not put it in the place of `data/`: a backup has no card pictures, no API keys and no `config.json`, and those would then be missing.
- Behind a reverse proxy that changes the `Host` header, signing in is refused until `OPENYUGI_ALLOWED_ORIGINS` names the address you open OpenYuGi with. The page and the log say so. With nginx, `proxy_set_header Host $host;` works as well.

## 🧭 First-run setup

1. Sign in with `admin` / `admin` and choose your own password.
2. Wait until the card database is there. OpenYuGi fetches it by itself at the first start; **System → Updates** shows how far it is.
3. Make a collection, then scan, add or import your first cards.

Card pictures are fetched when you first see them. To have all of them at once, use **Updates → Do it by hand → Card pictures**.

What is on your disk also works **offline**: collection, decks, orders and purchases. What has to be fetched, such as a picture you have never seen, comes when the connection is back, and no page waits for it.

## 🖥️ Using the application

| Page | What it is for |
| --- | --- |
| [Home](docs/Dashboard.md) | Value, new cards and what waits for you |
| [Cards](docs/Collection.md) | Your collection, filters, single cards |
| [Storage](docs/Storage.md) | Boxes and binders |
| [Sealed](docs/Ledger.md#on-the-pages) | Displays, packs and decks, closed and opened |
| [Sets](docs/BrowseSets.md) | What is in a set and what is missing |
| [Scan and Review](docs/CardScanning.md) | Add cards with the camera |
| [Add or remove](docs/BulkAdd.md) | Search and tap |
| [Import](docs/ImportTools.md) | Orders, tables, lists and backups |
| [Merge](docs/Collection.md#collections) | One collection out of two |
| [Decks](docs/DeckBuilder.md) | Build, check and playtest |
| [Money](docs/Ledger.md#on-the-pages) | Purchases, sales, profit and loss |
| [History](docs/History.md) | Every change, and undo |
| [Updates](docs/Updates.md) | What OpenYuGi fetches by itself, exchange rates, and **Do it by hand** |
| [Card catalog](docs/DBEditor.md) | Correct cards, printings and sets |
| [Settings](docs/Settings.md) | Account, keys, backup, a sample collection |

<img src="docs/images/home-phone.jpg" alt="Home on a phone" width="230"> <img src="docs/images/cards-phone.jpg" alt="Cards on a phone" width="230"> <img src="docs/images/card-phone.jpg" alt="A card on a phone" width="230">

![A deck](docs/images/deck.jpg)

## 📷 The card scanner

Open **Scan**, press **Start scanning** and put one card after the other under the camera. No picture leaves your computer. 🔒

- Show the whole card on a plain background of another colour.
- Go near enough that you can read the small set code in the picture.
- Use even light from the side. A reflection on the lower edge hides the set code.
- Browsers allow the live camera only on `localhost` or over HTTPS. Single pictures always work.

Please look at valuable cards yourself before you save them.

### How it recognises a card

```text
Picture from the camera
    ↓
Text recognition: name and effect text
    ↓
The artwork from the catalog is found in the picture
    ↓
The lower part of the card is straightened and read again
    ↓
Set code, rarity, edition and language, with all pictures of the card together
    ↓
Ready, or a question in Review
```

This runs in a process of its own, so the app stays quick meanwhile.

**Second look at hard cards** in the scan settings is optional and off at first. A small language model (Qwen3-VL 2B) then looks again at blurred set codes, "1st Edition" and cards that were not recognised, also on your own computer. Switching it on downloads 1.6 GB. It runs on Macs with Apple silicon, and more slowly on Windows and Linux with Intel or AMD processors.

📖 More in the [Card scanning guide](docs/CardScanning.md) and, for how it decides, in [Scanner core](docs/ScannerCore.md).

## 💾 Local data, backups, and offline use

There is no SQL or NoSQL database. Persistent application state is stored in ordinary files, primarily beneath `data/`.

| Path | Purpose |
| --- | --- |
| `data/collections/` | Collection JSON/YAML files and uploaded storage images |
| `data/decks/` | `.ydk` deck files and deck-group directories |
| `data/db/` | Card and set data; `overlay.json` holds your own changes to it |
| `data/images/` | Card pictures; the scanner compares with them |
| `data/sets/` | Cached set artwork |
| `data/banlists/` | Downloaded and custom banlists |
| `data/prices/` | Prices of every day, exchange rates. A missed day cannot be fetched again |
| `data/sources/`, `data/models/` | Files of the automatic updates; models of the scanner, with the second look if you switched it on. OpenYuGi fetches or makes them again |
| `data/ledger/`, `data/imports/` | Purchases, sales, sealed products and openings; imports and their source files |
| `data/audit/`, `data/changelogs/`, `data/operations/` | History of every change, and what undo needs |
| `data/scans/`, `data/scan_frames/` | Cards that wait to be saved, and their pictures |
| `data/preferences.json` | Last choices, the same in every browser |
| `data/backups/` | Backups that OpenYuGi makes by itself before an update |
| `data/ui_state.json`, `data/scanner_config.json` | Choices of versions before the web app; read once |
| `data/sessions.json` | Signed-in devices; holds only hashes of the session tokens |
| `config.json` | Application settings and the hashed local-account password |

The entire `data/` tree and `config.json` are ignored by Git because they are installation-specific and may contain private inventory or security state.

### 🛟 Backing up

**System → Settings → Backup** downloads a backup as one file and restores it. Passwords, keys and signed-in devices are never in it. The command line can do the same: `python -m src.cli backup export`.

Or stop OpenYuGi and copy `data/` and `config.json`. That copy also contains the password hash and the keys' hashes, so keep it as safe as the original.

Before an update changes your data, OpenYuGi makes a backup in `data/backups/` by itself. It is on the same disk, so keep another copy elsewhere, and try once whether it can be restored.

### The collection data model

The collection hierarchy separates card identity, printing identity, and physical copies:

```text
Collection
└── CollectionCard                 base card identity (`card_id`)
    └── CollectionVariant          set + rarity + artwork (`variant_id`)
        └── CollectionEntry        condition + language + edition + location
```

This structure is what lets OpenYuGi keep alternate artworks distinct for collectors while still resolving gameplay counts back to the base card. The complete model — field-by-field notes and an annotated collection JSON example — is documented in **[Architecture & Data Model](docs/Architecture.md#collection-data-model)**.

> ⚠️ Do not edit a collection file while OpenYuGi is running; the next application save may overwrite the external change.

## 🤖 Agents (MCP server)

OpenYuGi ships an [MCP](https://modelcontextprotocol.io) server so AI agents such as Claude Code and Claude Desktop can search the catalog, manage collections, storage and decks, enter and correct orders, and query the history. It calls the REST API with an API key, so the key's scope applies and every change appears in **History** under the key's name with source `mcp`. Full tool list and details: **[MCP server](docs/MCP.md)**.

1. Install the MCP package into OpenYuGi's environment: `pip install -r requirements-mcp.txt`. It is optional, so app builds stay lean.
2. Create a key in **Settings → Assistants and API**: scope `write` for collections and decks, `admin` for catalog changes, settings and backups.
3. Connect a client. The server runs from your OpenYuGi folder with its Python environment.

**Claude Code**:

```bash
claude mcp add openyugi --env PYTHONPATH=/path/to/OpenYuGi --env OPENYUGI_URL=http://127.0.0.1:8080 \
  --env OPENYUGI_API_KEY=oyk_your_key_here -- /path/to/OpenYuGi/venv/bin/python -m src.mcp
```

**Claude Desktop**, in `claude_desktop_config.json` (Settings → Developer → Edit Config):

```json
{
  "mcpServers": {
    "openyugi": {
      "command": "/path/to/OpenYuGi/venv/bin/python",
      "args": ["-m", "src.mcp"],
      "env": {
        "PYTHONPATH": "/path/to/OpenYuGi",
        "OPENYUGI_URL": "http://127.0.0.1:8080",
        "OPENYUGI_API_KEY": "oyk_your_key_here"
      }
    }
  }
}
```

Replace the placeholder key. The config file holds the key, so keep it private, and revoke the key in Settings if it leaks.

The MCP server writes no files by default. To let `backup_export` save backups itself, set `OPENYUGI_MCP_OUTPUT_DIR` to an existing folder in the same `env` block. It writes only inside that folder and never overwrites a file unless asked.

## 🔒 Configuration and security

OpenYuGi uses a single local account and session-based authentication. The pages themselves contain no data and load without signing in; everything they show, card pictures included, comes from routes behind the authentication middleware. Scripts and agents can call the `/api/v1` API with named, scoped API keys (`read`, `write`, `admin`) created in **Settings → Assistants and API** or with `python -m src.cli api-key create`; see **[REST API](docs/API.md)**.

- Default credentials are `admin` / `admin` — **change them first thing.**
- Passwords are stored as salted scrypt hashes in `config.json`, never as plaintext.
- A browser stays signed in for up to 365 days since its last use. A visible tab checks in hourly. Use **Log out** on shared devices. Changing the credentials signs out every other device.
- API keys are stored only as salted hashes in `data/api_keys.json` and shown once at creation; repeated failed sign-ins or key attempts are rate-limited.
- Sessions are random tokens in a cookie that scripts and other sites cannot use; `data/sessions.json` stores only their hashes and is readable only by its owner where the platform supports that.
- OpenYuGi does not configure TLS. If you expose it beyond localhost, place it behind a correctly configured HTTPS reverse proxy and restrict network access.

### Environment overrides

| Variable | Purpose |
| --- | --- |
| `OPENYUGI_ADMIN_USERNAME` | Override the configured login username |
| `OPENYUGI_ADMIN_PASSWORD_HASH` | Override the configured Werkzeug-compatible password hash |
| `OPENYUGI_HOST`, `OPENYUGI_PORT` | Address to listen on, like `--host` and `--port` |
| `OPENYUGI_ALLOWED_ORIGINS` | Addresses of the app behind a reverse proxy that changes the `Host` header, separated by commas, e.g. `https://cards.example.com` |
| `OPENYUGI_ALLOWED_HOSTS` | Names and addresses OpenYuGi answers under, separated by commas, e.g. `cards.example.com,192.168.1.5`. This machine itself always works. Not set: every name |
| `OPENYUGI_SECURE_COOKIES` | Set to `1`, `true`, or `yes` when serving exclusively through HTTPS |
| `OPENYUGI_OVERLAY_MIGRATION` | Set to `defer` to skip the one-time catalog overlay migration at startup (small servers); see `docs/Catalog.md` |
| `OPENYUGI_ENABLE_DEBUG_STATIC` | Expose the local `debug/` directory at `/media/debug`; use only for controlled debugging |
| `OPENYUGI_AUTO_UPDATES` | Set to `off` to stop everything that OpenYuGi fetches by itself, for example in a second copy; see `docs/Updates.md` |

The local-first model keeps collection data on your machine, but some actions intentionally contact external services, including YGOPRODeck, YGOResources, Yugipedia, Konami's ban list page, Cardmarket's price files, TCGCSV and the European Central Bank. [Updates](docs/Updates.md) lists what is fetched by itself and when; each of these sources can be switched off there. The scanner's files are not part of that: docTR comes with the first scan (GitHub), and the second look only if you switch it on (Hugging Face and GitHub). OpenYuGi does not pretend stale data is current just to stay offline.

## 🏗️ Architecture

OpenYuGi has a **FastAPI** server in Python with **Pydantic** models and local filesystem persistence, and a web app in **TypeScript** and **React**.

| Directory | Responsibility |
| --- | --- |
| `src/core/` | Domain models, configuration, persistence, constants, and changelogs; no UI code |
| `src/services/` | Collection mutation, APIs, authentication, pricing, images, imports, storage, and other integrations |
| `src/services/scanner/` | The scanner: finds the card in a picture, reads it and decides which printing it is |
| `src/web/` | The server around the API: start, sessions, protection against other sites, card pictures, the built web app |
| `web/` | The web app in TypeScript and React |
| `src/api/` | Authenticated FastAPI request models and `/api/v1` routes |
| `src/mcp/`, `src/cli.py` | The MCP server for assistants, and the command line |
| `tools/` | Checks of a finished package |
| `tests/` | Automated test suite |
| `docs/` | Feature guides and screenshots |
| `data/` | Runtime user data and caches; ignored by Git |

At a high level, every inventory change loads a `Collection` Pydantic model, goes through `CollectionEditor`, records a changelog operation, and is written back as a full replacement file; open pages then load what changed. A change that also touches purchases, imports or scans happens completely or not at all (`src/services/operations.py`). Background work — network calls, heavy computation, the scanner pipeline — is kept off the event loop.

📐 The full technical deep dive — the core implementation rules, the collection transaction flow, drag-and-drop internals, the authenticated `/api/v1` surface, the scanner threading model, and the complete on-disk data model — lives in **[Architecture & Data Model](docs/Architecture.md)**.

> [`AGENTS.md`](AGENTS.md) is the authoritative architectural manual for contributors and coding assistants. Read it before changing implementation code.

## 🛠️ Development

### Run from source

```bash
python main.py
```

Always run commands from the repository root. Relative paths such as `data/collections/` and `config.json` are intentional.

### Run tests

Into the environment that already has `requirements.txt`:

```bash
python -m pip install -r requirements-test.txt
python -m pytest tests/
```

`requirements-test.txt` alone is enough for everything but the scanner; tests that need OpenCV are then skipped.

The web app needs [Node.js](https://nodejs.org) 22.12 or newer and has its own checks, run in `web/` after `npm ci --ignore-scripts`:

| Command | What it does |
| --- | --- |
| `npm run types`, `npm run lint`, `npm test` | Types, rules for the code, unit tests |
| `npm run build` | Builds the pages into `src/web/dist` and checks their size. After a change to the pages, commit the result too, built with Node 22 |
| `npm run e2e` | Browser tests against a server of their own with invented data |
| `npm run e2e -- e2e/money --project=chromium-390` | Only one folder, in one browser and width |

The browser tests need `npx playwright install chromium webkit` once, and the Python environment active (or `PYTHON` with the path of its Python). They use port 8110; `WEB_TEST_PORT` changes it.

To work on the pages, start the server with `python main.py --port 8110 --no-browser`, and beside it `npm run dev` in `web/`. OpenYuGi keeps its data in the folder you start it from, so try things out in a separate checkout, never in the one with your collection.

After a change to the API, run `python -m src.cli openapi > web/openapi.json`, and then `npm run api` in `web/`.

Tests must isolate user data in temporary directories. Mock OpenCV, network requests, and other optional or heavyweight integrations where the test does not specifically exercise them. Never write test fixtures into the real `data/` directory.

### Build a distributable application

The three desktop workflows run only in [DJ-Cat-N-Cheese/Yu-Gi-Oh-Card-Tracker](https://github.com/DJ-Cat-N-Cheese/Yu-Gi-Oh-Card-Tracker) on pull requests targeting `main` and pushes to `main`. A new commit cancels an older build of the same pull request. Each build uses the committed web app.

To start one by hand, open Actions in that repository, choose **Build Windows Executable**, **Build Linux Executable** or **Build macOS Executable** and select **Run workflow**. Download the artifact after the checks pass. Pull request artifacts are kept for 3 days, other builds for 14 days. These are test builds. The workflows publish no release.

| Target | Archive inside the artifact | Run from the unpacked `OpenYuGi` folder |
| --- | --- | --- |
| Windows x86-64 | `OpenYuGi-Windows-x86_64.zip` | `.\OpenYuGi.exe --host 127.0.0.1` |
| Linux x86-64 | `OpenYuGi-Linux-x86_64.tar.gz` | `./OpenYuGi --host 127.0.0.1` |
| macOS Apple silicon | `OpenYuGi-macOS-arm64.tar.gz` | `./OpenYuGi --host 127.0.0.1` |

Extract the entire archive into a new folder. Keep `_internal` beside the executable. The commands above limit access to this computer. Use invented data for testing. The Windows executable is unsigned and the Mac executable has an ad hoc signature without notarization.

#### Make a test build locally

Use a fresh checkout and an active Python 3.11 environment on the target operating system. Start in the repository root. The build uses the committed pages in `src/web/dist`. If you changed the pages, rebuild them first as described above.

On Apple silicon, install the Xcode command line tools and run these extra steps **before** installing the requirements. They build OpenCV without FFmpeg. The Mac workflow caches this wheel. A local build can require the version of macOS it was built on. Check it on the target Mac before sharing it.

```bash
bash tools/build_mac_opencv.sh
python -m pip install 'numpy<2' mac-wheels/*.whl
```

On every system, run

```bash
python -m pip install -r requirements.txt
python -m pip install pyinstaller==6.22.3
python build.py
```

On macOS only, run `codesign --force --deep -s - dist/OpenYuGi/OpenYuGi`. Then on every system, run

```bash
python tools/desktop_archive.py
python tools/check_build.py
```

The first command writes the archive in the repository root and unpacks it into `dist/OpenYuGi` for testing. Each run keeps the original build in a new `build/before-archive-*/OpenYuGi` folder and prints its path. On macOS it checks the OpenCV backend and linked libraries for FFmpeg before packaging.

The second command starts the unpacked program in a temporary folder, checks the web page, assets and session, reads a PDF and checks the scanner readers. On Linux it also reads a drawn card with docTR. This needs internet access and downloads about 165 MB of models to a temporary cache. These models stay out of the archive. A successful check says nothing about the speed or accuracy of scans from a real camera.

Before sharing a build, check the log for missing license texts and review [THIRD-PARTY.txt](THIRD-PARTY.txt). A passing license check means it could name the parts it detected.

### Contribution workflow

1. Fork the repository and create a focused branch from `main`.
2. Read [`AGENTS.md`](AGENTS.md) and the [`docs/`](docs/Home.md) guide for the subsystem you intend to change.
3. Keep domain logic in `src/core/` or `src/services/`; keep presentation in `web/`.
4. Add or update isolated tests for behavioral changes.
5. Run `python -m pytest tests/` from the repository root and, after a change to the pages, the checks in `web/`.
6. Check `git diff` for generated images, logs, caches, local data, and credentials before committing.
7. Open a pull request that explains the problem, solution, verification, and any new dependencies or migration concerns.

## 🩹 Troubleshooting

Quick fixes for the most common snags are below. For scanner-specific issues and more operating help, see the [FAQ & Troubleshooting guide](docs/FAQ_Troubleshooting.md).

<details>
<summary><strong>The application does not start</strong></summary>

- Confirm the virtual environment is active and rerun `python -m pip install -r requirements.txt`.
- Run `python main.py` from the repository root.
- Read the terminal output and `logs/app.log` for the first exception.
- If port 8080 is already occupied, stop the other process or start OpenYuGi with `--port 8081`.
- If `config.json` cannot be read, OpenYuGi does not start and leaves the file as it is. Repair it, or move it aside and start again for new settings (the sign-in is then `admin`/`admin`: change it at once). Keep the old file until any needed settings are recovered.
</details>

<details>
<summary><strong><code>ModuleNotFoundError</code></strong></summary>

The usual causes are an inactive virtual environment, an incomplete dependency installation, or launching from another working directory. Activate the environment, install `requirements.txt`, and run from the checkout root.
</details>

<details>
<summary><strong>Images are missing</strong></summary>

- Check the network connection for an image that has not been cached.
- Confirm the process can write to `data/images/` and `data/sets/`.
- **Updates → Do it by hand → Card pictures** fetches what is missing.
</details>

<details>
<summary><strong>Saving reports <code>PermissionError</code> or <code>Access denied</code></strong></summary>

Close editors that have the collection file open and temporarily pause software that locks files, such as aggressive antivirus scanning or cloud-sync clients. OpenYuGi retries short-lived Windows replacement failures, but it cannot save through a persistent external lock.
</details>

<details>
<summary><strong>The UI freezes during a development change</strong></summary>

A synchronous file operation, network request, or CPU-heavy task is probably running in the server's event loop. Move it to `await io_bound(...)` from `src/services/async_utils.py`, use an async client, or use the scanner-style worker and event queue.
</details>

<details>
<summary><strong>The camera is black or unavailable</strong></summary>

- Grant camera permission in the browser and operating system.
- Close Zoom, Discord, OBS, or other applications using the camera.
- Refresh the Scan page after permissions change.
- Use localhost or HTTPS; browsers may restrict cameras in insecure non-local contexts.
</details>

<details>
<summary><strong>The scanner cannot find the card</strong></summary>

- Make the full card visible with a contrasting, uncluttered background.
- Reduce sleeve and foil glare with diffuse side lighting.
- Go near enough that you can read the set code in the picture.
- On Windows and Linux reading takes about three seconds per picture.
- On a Mac, make room until 18 GB are free if the page asks for it. With less, a simpler text reader works and asks more.
</details>

<details>
<summary><strong>A database or banlist refresh fails</strong></summary>

These operations depend on external services and their current response formats. Preserve the existing local cache, check the network and logs, and retry later rather than deleting usable data immediately.
</details>

## 📚 Documentation index

The README is the front door; these guides are the rooms. 🚪

| Guide | Scope |
| --- | --- |
| [Documentation home](docs/Home.md) | Short index of feature documentation |
| [REST API](docs/API.md) | API keys, scopes, actor context, errors, and curl examples for `/api/v1` |
| [MCP server](docs/MCP.md) | Connecting agents (Claude Code, Claude Desktop), tools, safety |
| [Architecture & Data Model](docs/Architecture.md) | Stack, implementation rules, transaction flow, API, and the on-disk data model |
| [Home](docs/Dashboard.md) | Value, new cards and what waits for you |
| [Cards](docs/Collection.md) | Collection, filters and single cards |
| [Storage](docs/Storage.md) | Boxes, binders, location details, and card movement |
| [Decks](docs/DeckBuilder.md) | Building, ban lists, playtest, import and export |
| [Sets](docs/BrowseSets.md) | What is in a set and what is missing |
| [Add or remove](docs/BulkAdd.md) | Many cards in or out without scanning |
| [Import](docs/ImportTools.md) | Orders, tables, lists and backups |
| [Card catalog](docs/DBEditor.md) | Correcting cards, printings and sets |
| [Card Scanning](docs/CardScanning.md) | Using the scanner, what it asks and what helps |
| [Settings](docs/Settings.md) | Account, keys, backup and restore, what is taken over from older versions |
| [Updates](docs/Updates.md) | What is fetched by itself, and exchange rates |
| [Prices](docs/Prices.md) | How the value of a card is found |
| [Money and sealed products](docs/Ledger.md) | Purchases, sales, openings, profit and loss |
| [Catalog](docs/Catalog.md) | How your own changes to cards are kept |
| [Scan session](docs/ScanSession.md), [scanner core](docs/ScannerCore.md) | How scanning works inside |
| [History](docs/History.md) | Audit log of every change, its filters and API |
| [FAQ and troubleshooting](docs/FAQ_Troubleshooting.md) | Additional operating and scanner help |
| [Cross-platform beginner tutorial](docs/Cross%E2%80%91Platform%20Beginner%20Tutorial%20to%20Run%20Yu%E2%80%91Gi%E2%80%91Oh%E2%80%91Card%E2%80%91Tracker%20on%20Windows%2C%20macOS%2C%20and%20Ubuntu%20Using%20Conda.md) | Detailed Conda setup on Windows, macOS, and Ubuntu |

A printable [beginner guide](docs/openyugi_beginner_guide.pdf) is also included. 📄

## ⚖️ License and legal notice

OpenYuGi is released under the [MIT License](LICENSE).

To read older US prices it uses [py7zr](https://github.com/miurahr/py7zr), unchanged and as a separate package, under the GNU Lesser General Public License 2.1 or later. Without that package everything else works. The ready-made builds contain more parts under their own licenses; [THIRD-PARTY.txt](THIRD-PARTY.txt) names them. Older US prices come from [TCGCSV](https://tcgcsv.com/), exchange rates from the [European Central Bank](https://www.ecb.europa.eu/).

This is a fan-made, open-source project. It is **not** affiliated with, endorsed, sponsored, or approved by Studio Dice, Shueisha, TV Tokyo, Konami, or their affiliates.

Yu-Gi-Oh! and related names and indicia are trademarks or copyrighted material of their respective owners. Card images and text retrieved from external services remain the property of their respective rights holders. OpenYuGi uses that material to support personal collection management and deck-building workflows; the MIT license applies to this project's software, not to third-party card assets or data.
