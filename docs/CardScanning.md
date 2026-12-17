# AI Card Scanner Documentation

## 1. Overview & Design Philosophy

The OpenYuGi AI Card Scanner is a **local-first, hands-free computer vision system** built for rapid, high-precision Yu-Gi-Oh! card ingestion via a standard webcam. All core recognition runs locally on your machine with zero required cloud uploads, zero silent guesses on uncertain printings, and non-blocking review for ambiguous cards.

Key architectural pillars:

1. **Tiered Local-First Recognition Pipeline (Tiers 0–2 + Optional Async Tier 3)** — Fast O(1) indexed lookups and targeted Region-of-Interest (ROI) OCR handle clean cards in a single pass, escalating to enhanced verification only when confidence is low.
2. **Continuous Hands-Free Scanning & Identical-Copy Swap Detection** — A deterministic, 2-frame-debounced state machine (`CardReplacementStateMachine`) automatically captures cards on placement and detects physical card swaps—even for identical copies of the same card.
3. **Multi-Frame Rarity, Edition, Language & Alt-Art Recognition** — Aggregates specular/foil, FFT directional, and LAB color features across a short frame burst, constrained by the card database. Uncertain multi-rarity sets are **never silently guessed**.
4. **Non-Blocking Uncertainty Review Queue** — Ambiguous rarities, alt-arts, or low-confidence scans route to a persistent, keyboard-driven review queue (`ReviewQueueService`) shared with Import Tools, keeping live capture uninterrupted.

---

## 2. Hardware & Compute Setup

### Requirements
* **Webcam**: 1080p resolution recommended so small text (Set IDs, 8-digit passcodes, and 1st Edition stamps) resolves cleanly.
* **Lighting**: Bright, even, diffused lighting is critical.
  * *Avoid*: Direct overhead spotlights that create blown-out white glare on glossy sleeves or foil art boxes.
  * *Best*: Angled desk lamp or diffused natural light; slight tilt during a multi-frame burst actually helps distinguish foil tiers.
* **Compute (`select_compute_device`)**:
  * Automatically selects the fastest available backend in priority order: **NVIDIA CUDA (`cuda`) → Apple Silicon Metal (`mps`) → CPU (`cpu`)**.
  * Runs cleanly on CPU-only systems and degrades gracefully when optional ML/CV packages (`cv2`, `torch`, `ultralytics`, `easyocr`, `doctr`) are not installed.

### Initial Configuration
1. Navigate to the **Scan Cards** (`/scan`) page.
2. Select your webcam device in the capture panel and click **Start**.
3. Choose your **Target Collection**, default **Condition**, fallback **Language**, and optional **Storage Location** (e.g., `Binder 1`) in the session bar.

---

## 3. Tiered Local-First Recognition Pipeline

`ScannerManager` executes recognition off the NiceGUI event loop in a dedicated worker thread, emitting structured events consumed by the UI.

### O(1) Format-Safe Database Indexes
Before matching, `YgoApiService` maintains O(1) lookup tables keyed by:
* Exact Set Code (e.g., `LOB-EN001`)
* Format-safe normalized Set Code (preserving set prefix and card number while normalizing regional tokens such as `LOB-G001` ↔ `LOB-EN001` without collapsing distinct formats)
* 8-digit Passcode and card/image ID
* Normalized card name (diacritic-folded, punctuation-stripped)

### Pipeline Tiers

| Tier | Stage | Purpose & Escalation Trigger |
| :--- | :--- | :--- |
| **Tier 0** | **Card Gate & 4-Way Orientation** | Detects card boundaries (Contour, White-BG Contour, or YOLO-OBB), warps to canonical `600×875` upright space, checks 0°/90°/180°/270° layout orientation, and rejects non-card frames early. |
| **Tier 1** | **Fast Local Identification** | Runs vectorized cosine-similarity art search against the local `.npz` embedding index (`art_index_yolo.npz`, pickle-free atomic NumPy archive) in parallel with single-pass targeted ROI OCR (`roi_set_id`, `roi_name`, `roi_desc`), multi-frame rarity/edition/language analysis, and O(1) DB scoring. |
| **Tier 2** | **High-Accuracy Verification** | Triggered **only** when Tier 1 confidence or margin is below threshold. Applies LAB L-channel CLAHE contrast enhancement, shifted multi-crop ROI OCR, optional secondary OCR engine (`doctr` / `easyocr`), and ORB artwork verification. |
| **Tier 3** | **Optional Async VLM Fallback** | Pluggable `FallbackRecognizer` protocol (`src/services/scanner/fallback.py`). Defaults to `DisabledFallbackRecognizer` (100% offline, zero downloads). Optional local (e.g., MLX/Ollama) or explicitly opted-in adapters can enrich unresolved review-queue items asynchronously without ever blocking live capture. |

### Safe `.npz` Art Embeddings
Art embeddings are stored in `art_index_yolo.npz` using standard NumPy `.npz` archives (no `pickle` deserialization) with atomic temp-file writes. Embeddings are extracted from the canonical `roi_art` crop so index entries align directly with Tier 1 query crops.

---

## 4. Continuous Hands-Free Scanning & Identical-Copy Swap Detection

Hands-free ingestion is driven by `CardReplacementStateMachine` (`src/services/scanner/session_state.py`), a pure-Python deterministic state machine mirrored by the browser HUD loop.

### Lifecycle States (`ScanSessionState`)
`IDLE` → `SETTLING` → `CAPTURE_READY` → `LOCKED_STATIONARY` → (`ABSENT_DEBOUNCE` or `SWAP_DETECTED`) → `SETTLING`

1. **Placement & Settle**: When a card enters the frame and remains calm (`motion_mad <= 5.0`) for `settle_frames` (default `2`), the machine emits a capture trigger (`INITIAL_PRESENT` or `PRESENT_AFTER_ABSENT`) and locks onto the card's pose and visual signature.
2. **Stationary Lock**: Sub-threshold camera jitter while the same card sits undisturbed produces **zero** duplicate triggers.
3. **2-Frame-Debounced Physical Swap Detection**: While `LOCKED_STATIONARY`, three independent physical signals unlock and re-arm capture so even **identical copies of the same card** (identical `dhash`) are captured reliably without requiring manual clicks:
   * **Signal 1 — Removal / Motion Burst**: Card absent for `2` consecutive frames (`ABSENT_DEBOUNCE`), or an inter-frame motion burst (`motion_mad >= 14.0` for `2` frames, e.g., hand swipe).
   * **Signal 2 — Physical Pose Shift (Drop-on-Top)**: Sustained displacement (`>= 10 px` or `>= 2.5%` normalized), rotation (`>= 1.5°`), or scale delta (`>= 5%`) across `2` consecutive frames (`POSE_SHIFT`).
   * **Signal 3 — Subtle Visual / Illumination Shift**: Sustained aligned crop `1 - NCC >= 0.085`, border MAD delta `>= 8.0`, histogram delta `>= 0.12`, or glare/edge shift across `2` consecutive frames (`SUBTLE_VISUAL_SHIFT`), or large perceptual hash jump (`dhash >= 10/64` bits, `DIFFERENT_CARD_DHASH`).
4. **Force Copy Fallback**: If a stack of identical cards is placed with zero measurable pose or illumination change, pressing **Force Copy** (or keyboard shortcut) emits an explicit `FORCE_COPY` capture without interrupting the session.
5. **Slot Tracking (`SessionSlotTracker`)**: Automatically increments binder page/slot labels (e.g., `Binder 1 / P1-S1` → `P1-S2`) with rewind support on undo.

---

## 5. Multi-Frame Rarity, Edition, Language & Alt-Art Recognition

`MultiFrameRarityClassifier` (`src/services/scanner/rarity_classifier.py`) operates in canonical `600×875` warped card space using pure NumPy (with optional OpenCV acceleration):

### 6 Canonical Visual Rarity Tiers
Database rarity strings are mapped into six visual tiers:
1. `Common`
2. `Rare`
3. `Super Rare`
4. `Ultra Rare`
5. `Secret Rare`
6. `Textured Holo` (Ultimate, Collector's, Quarter Century Secret, Starlight, Ghost, Pharaoh's, etc.)

### Multi-Frame Features & Non-Guessing Abstention
* Extracts per-frame and temporal features across a short burst (typically 3–5 frames): specular highlight centroid travel, 96×96 directional FFT ratios (diagonal Secret Rare crosshatch vs. cardinal texture), LAB chroma/luminance variance across `roi_art`, `roi_name`, and outer border strips.
* **Database-Constrained Resolution (`constrain_with_db_rarities`)**:
  * **Single-rarity printing**: If the matched set code only exists in one rarity in the database, the printing resolves deterministically without guessing.
  * **Multi-rarity printing (e.g., `RA01` / Rarity Collection sets)**: Auto-accepts **only** when `frame_count >= 3`, top probability `>= 0.95` (`DEFAULT_TAU_CONF`), and margin over runner-up `>= 0.45` (`DEFAULT_TAU_MARGIN`).
  * **Single-frame safety guard**: Multi-rarity sets never auto-accept from a single frame—they always route to the Review Queue.
* **Optional Local Calibration**: Users can calibrate a temperature-scaled `CalibratedLogReg` model to their specific webcam and lighting setup, saved locally to `data/rarity_calibration.json`.

### Edition, Multilingual Language & Constrained Alt-Art
* **Edition Detection**: Inspects both pre-Series 9 (`ROI_1ST_ED_LEGACY` below the art box) and Series 9+ (`ROI_1ST_ED_SERIES9` along the bottom-left strip) for localized `1st Edition` and `Limited Edition` tokens (`1st`, `1. Auflage`, `1re Édition`, `1a Edizione`, `1a Edición`, `1ª Edição`, `Limited`, etc.), falling back to ink-ratio heuristics when OCR text is faint.
* **Language Detection**: Parses Set Code regional prefixes (`EN`, `DE`, `FR`, `IT`, `ES`, `PT`, `JP`, `KR`, `E`/`G`/`F`/`I`/`S`/`P`) first, with a pure-Python character-trigram fallback (`CharTrigramLangFallback`) over `EN`/`DE`/`FR`/`IT`/`ES`/`PT` when the set code lacks a region tag.
* **Constrained Alt-Art Matching**: When a card has multiple artworks in the database, `match_alt_art_multiframe` scores `roi_art` descriptors strictly against the candidate artwork set for that card ID and routes close ties to the Review Queue.

---

## 6. Non-Blocking Uncertainty Review Queue

Instead of halting live scanning with modal popups, any scan with `ambiguous_rarity`, `ambiguous_art`, `ambiguous_variant`, or `low_confidence` is enqueued in `ReviewQueueService` (`src/services/review_queue.py`) and persisted atomically to `data/review_queue.json`.

### Shared with Import Tools
Both the Scanner (`source="scan"`) and Import Tools (`source="import"`) feed the same reusable `UncertaintyReviewPanel` component (`src/ui/components/uncertainty_review.py`):

* **Keyboard Triage**: Use number keys (`1`–`9`) to pick a ranked candidate, `S` to skip, `D` to discard, and `Z` / Undo to revert the last resolution.
* **Batch Resolution**: Select multiple pending items from the same set/card group and apply a single resolution in one click via `batch_resolve(...)`.
* **Staging & Commit**: Resolved items join your staging session and commit cleanly to your Target Collection via `CollectionEditor` (the sole authorized collection mutator), preserving existing metadata and storage definitions.

---

## 7. Advanced Configuration (Debug Lab) & Troubleshooting

The **Debug Lab** tab exposes pipeline diagnostics and tuning controls:
* **Preprocessing Modes**: Classic (dark mat), Classic (White BG), or YOLO-OBB (`yolov8n-obb` / `yolo26l-obb`) for cluttered desks.
* **OCR Engine**: `EasyOCR` (fast default) or `DocTR` (higher accuracy on small/non-English text).
* **Art Index Rebuild**: Click **Index Images** to build or refresh `art_index_yolo.npz` from `data/images`.
* **Visualizations**: Inspect the raw capture, `600×875` perspective warp, and ROI overlay boxes (`roi_name`, `roi_art`, `roi_set_id`, `roi_1st_ed`).

### Common Issues
* **Repeated Review Queue routing on foil sets**: This is intentional safety behavior when lighting is flat or single-frame mode is active. Use diffused angled light, enable multi-frame burst capture, or calibrate `data/rarity_calibration.json` for your webcam.
* **No card detected / Tier 0 rejection**: Ensure high contrast between the card border and desk surface, or switch Preprocessing Mode to **Classic (White BG)** or **YOLO**.
* **Art Match unavailable**: Run **Index Images** in Debug Lab to generate `art_index_yolo.npz`.
