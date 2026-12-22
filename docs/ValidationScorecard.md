# OpenYuGi Ground-Up Redesign — Integrated Validation Scorecard

> A record of one earlier check. The pages (NiceGUI) and the scanner (EasyOCR, YOLO) it names have been replaced since; see [Architecture](Architecture.md) and [ScannerCore](ScannerCore.md).

This scorecard summarizes end-to-end verification of the integrated OpenYuGi redesign (tracking issue `#537`), combining all ten feature PRs (`#551`–`#560`) across the tiered recognition pipeline, continuous hands-free scanning, multi-frame rarity/variant recognition, non-blocking uncertainty review, pluggable import engine, redesigned import tools & DB pricing sync, large-collection search & storage retrieval, Deck Builder & WCAG 2.2 AA usability overhaul, and the manual 2-deck Playtest Board.

---

## 1. Integration & Automated Test Suite Verification

All ten feature branches merged cleanly onto `main` with **zero merge conflicts** using Git's default `ort` strategy.

| Verification Check | Result | Duration | Notes |
| :--- | :--- | :--- | :--- |
| **Integrated Merge Check (`#551`–`#560`)** | **PASS (0 conflicts)** | — | Clean merge of `main` + `feat/two-deck-playtest-board` (`#544`/`#547`/`#548`) + `feat/import-tools-ui-redesign` (`#543`/`#546`). |
| **Full `pytest tests/`** | **378 passed, 0 failed** | `13.11 s` | All unit, service, scanner, import, UI-wiring, and playtest suites green. |
| **Lightweight CI Simulation** | **377 passed, 1 skipped, 0 failed** | `5.90 s` | Executed with `cv2`, `scipy`, `torch`, `ultralytics`, `easyocr`, `doctr`, and `langdetect` hard-blocked via `sys.meta_path`. |

> **CI Isolation Note**: During full/lightweight `pytest`, module-level `PricingService` initialization creates an empty `data/prices/` directory if absent. No user collection JSONs, database caches, or `config.json` files are written during tests; tightening `PricingService` lazy directory creation is tracked as a minor CI-isolation follow-up.

---

## 2. Target-vs-Measured Scorecard (`#537` Goals)

All measurements below were recorded on the 100% integrated tree on Apple Silicon (`arm64`, Python 3.11).

| `#537` Goal Area | Target | Measured Result | Status |
| :--- | :--- | :--- | :--- |
| **Hands-Free Capture Ack Latency** | `< 500 ms` | **`133.3 ms`** (4 frames at 30 fps: 2-frame debounce + 2-frame settle); state-machine CPU overhead **`1.83 µs` median** (`7.33 µs` p95) | **PASS** |
| **Identical-Copy Swap Detection** | High recall, minimal Force Copy | **30 / 30 (100.0%)** swaps triggered across remove-and-replace, drop-on-top pose shift, and subtle visual/illumination shift; **0 / 60 (0.0%)** false triggers on stationary jitter | **PASS** |
| **Exact-Printing & Rarity Abstention** | Zero silent guesses on uncertain rarities | **25 / 25 (100.0%)** ambiguous multi-rarity (`RA01`-style) bursts abstained (`0` silent guesses); **`7.78 ms`** median per 5-frame burst; single-rarity DB sets resolve deterministically (`100%`); single-frame safety guard blocks multi-rarity auto-accept even at `0.99` confidence | **PASS** |
| **13.5k-Card Multilingual Fuzzy Search** | `< 50 ms` | Catalog of **13,502 cards** (index build `178.4 ms`): **`rapidfuzz` avg `8.69 ms` / max `15.04 ms`** (100% top-1 across exact EN, typo EN, diacritic-folded DE, multilingual DE, set code, passcode); **`difflib` fallback avg `17.30 ms` / max `34.03 ms`** (100% top-1); O(1) set-code/passcode lookup **`0.00 ms`** | **PASS** |
| **Bulk Import Zero Silent Drops** | `0` silent line drops; metadata preserved | **1,000-row CSV** staged in **`221.24 ms`**: `900` auto-matched + `80` routed to `ReviewQueueService` (`ambiguous_rarity`) + `20` explicitly reported in `unparsed_count` = **1,000 / 1,000 accounted (`0` silent drops)**. Batch-resolving 80 items: **`7.53 ms`**; dry-run preview: **`7.17 ms`**; `CollectionMerger` commit: **`7.79 ms`** with existing cards & storage definitions **100% preserved**; snapshot Undo Import rollback: **`1.22 ms`** | **PASS** |
| **Cardmarket HTTP 403 / Cloudflare Fallback** | Graceful structured fallback, no silent crash | Verified via `PricingSyncHelper` unit & integration suite: HTTP 403 / Cloudflare challenge surfaces structured guidance and falls back cleanly to **YGOPRODeck** and **Price Guide JSON** imports | **PASS** |
| **WCAG 2.2 AA & Global Navigation** | Accessible contrast, keyboard nav, `⌘K`/`Ctrl+K`, mobile responsiveness | Verified in unit tests + live Chromium E2E: `⌘K`/`Ctrl+K` Command Palette opens with input anchored above results; `0 px` horizontal overflow at `390×844` mobile viewport | **PASS** |
| **2-Deck Playtest Sandbox Isolation** | Deterministic Master Rule 5 sandbox, Undo/Redo, zero deck mutation | **100 mixed duel actions** executed in **`101.75 ms`**; **100× Undo** (`99.24 ms`) restored exact initial state; **100× Redo** (`108.36 ms`) restored exact final state; **0 mutations** to source P1/P2 `Deck` objects | **PASS** |

---

## 3. Live Chromium E2E Route Verification Matrix

Executed headless Chromium (Playwright) against a live NiceGUI server running the integrated codebase across all 8 application routes, authentication, interactive navigation, and mobile viewports.

| Check | Route / Viewport | HTTP / Result | Console Errors | Page Errors | HTTP 5xx | Status |
| :--- | :--- | :--- | :---: | :---: | :---: | :---: |
| Authentication Flow | `/login` → `/` | Authenticated redirect | 0 | 0 | 0 | **PASS** |
| Home / Dashboard | `/` (`1440×900`) | `200 OK` (`1,272` chars) | 0 | 0 | 0 | **PASS** |
| Collection Browser | `/collection` (`1440×900`) | `200 OK` (`2,033` chars) | 0 | 0 | 0 | **PASS** |
| Storage & Binder View | `/storage` (`1440×900`) | `200 OK` (`336` chars) | 0 | 0 | 0 | **PASS** |
| Deck Builder | `/decks` (`1440×900`) | `200 OK` (`1,225` chars) | 0 | 0 | 0 | **PASS** |
| 2-Deck Playtest Board | `/playtest` (`1440×900`) | `200 OK` (`477` chars) | 0 | 0 | 0 | **PASS** |
| AI Card Scanner | `/scan` (`1440×900`) | `200 OK` (`968` chars) | 0 | 0 | 0 | **PASS** |
| Import Tools | `/import` (`1440×900`) | `200 OK` (`1,623` chars) | 0 | 0 | 0 | **PASS** |
| DB & Pricing Editor | `/db_editor` (`1440×900`) | `200 OK` (`2,374` chars) | 0 | 0 | 0 | **PASS** |
| Command Palette (`⌘K` / `Ctrl+K`) | `/` (`1440×900`) | Visible; input above results | 0 | 0 | 0 | **PASS** |
| Deck Builder Sub-Nav | `/decks` (`1440×900`) | `Test Hand` & `Storage Pull-List` present; tab switch verified | 0 | 0 | 0 | **PASS** |
| Mobile Overflow Check | `/decks` (`390×844`) | `0 px` horizontal overflow | 0 | 0 | 0 | **PASS** |
| Mobile Overflow Check | `/collection` (`390×844`) | `0 px` horizontal overflow | 0 | 0 | 0 | **PASS** |

**Overall Live E2E Result**: **13 / 13 checks PASS**, `0` console errors, `0` uncaught page errors, `0` HTTP 5xx responses.

---

## 4. Hardware & Real-World Validation Caveats

To keep this scorecard transparent for maintainers and contributors, the following boundaries separate what was verified synthetically in CI/local runs from what benefits from physical hardware testing:

1. **Physical Webcam & Foil Glare Variance**:
   * The multi-frame rarity classifier (`MultiFrameRarityClassifier`), abstention thresholds (`tau_conf=0.95`, `tau_margin=0.45`), and swap state machine (`CardReplacementStateMachine`) were validated on synthetic multi-frame bursts and deterministic frame observation traces.
   * Real-world webcams vary widely in auto-exposure, white balance, sensor noise, and sleeve glare. High-rarity textured foils (Starlight, Quarter Century Secret, Collector's Rare, Ultimate Rare) under glossy sleeves will benefit from contributor webcam testing and local calibration saved to `data/rarity_calibration.json`.
2. **Continuous Scan End-to-End Camera Loop Throughput**:
   * State-machine latency (`1.83 µs`/frame, `133.3 ms` 4-frame ack at 30 fps) was measured directly; real-world end-to-end cards-per-minute depends on webcam autofocus speed, lighting quality, and whether OCR runs on GPU (`cuda`/`mps`) vs. CPU.
3. **Optional Tier 3 VLM Adapters**:
   * The `FallbackRecognizer` async protocol and `DisabledFallbackRecognizer` default are unit-tested; concrete local VLM backends (e.g., MLX / Ollama) are intentionally optional and not bundled or benchmarked in core CI.
4. **Live External Pricing Endpoints**:
   * Cardmarket HTTP 403 / Cloudflare handling and YGOPRODeck / Price Guide JSON fallbacks were validated with deterministic HTTP mocks; live third-party site markup or rate-limiting policies can change over time.
5. **Playtest Board Active Duel Rendering**:
   * On a fresh installation with no saved decks in `data/decks/`, `/playtest` renders its empty-state deck selector cleanly (`200 OK`, 0 errors). Active duel board interactions, Master Rule 5 zone logic, and 100-action Undo/Redo are covered by unit/integration tests (`tests/test_playtest_board.py`).
