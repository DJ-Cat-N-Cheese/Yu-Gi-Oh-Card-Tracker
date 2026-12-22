# AI Card Scanner Documentation

## 1. Overview & Design Philosophy

The OpenYuGi AI Card Scanner is a **local-first, hands-free computer vision system** built for rapid, high-precision Yu-Gi-Oh! card ingestion via a standard webcam. All core recognition runs locally on your machine with zero required cloud uploads, zero silent guesses on uncertain printings, and non-blocking review for ambiguous cards.

Key architectural pillars:

1. **Tiered Local-First Recognition Pipeline (Tiers 0–2 + Optional Async Tier 3)** — Fast O(1) indexed lookups and targeted Region-of-Interest (ROI) OCR handle clean cards in a single pass, escalating to enhanced verification only when confidence is low.
2. **Continuous Hands-Free Scanning & Identical-Copy Swap Detection** — The browser waits for focus and the server filters duplicate frames. Use Force Copy for identical cards without a visible swap.
3. **Multi-Frame Rarity, Edition, Language & Alt-Art Recognition** — Aggregates specular/foil, FFT directional, and LAB color features across a short frame burst, constrained by the card database. Uncertain multi-rarity sets are **never silently guessed**.
4. **Non-Blocking Uncertainty Review Queue** — Ambiguous rarities, alt-arts, or low-confidence scans route to a persistent, keyboard-driven review queue (`ReviewQueueService`) shared with Import Tools, keeping live capture uninterrupted.

---

### Hybrid recognition

In **Scan Cards → settings**, macOS defaults to **Hybrid recognition**. Source checkouts need Swift and Vision from the Xcode command line tools. The macOS build bundles the native helper. Opening the scanner prewarms both local readers with a synthetic text sample. Accurate Vision can take **1–3 minutes** on first use. Hands-free captures queue in memory during warmup, with one shared wait of up to 210 seconds. Keep the page open. At 75% capacity the scanner warns you to pause swapping. Manual scans can bypass waiting hands-free requests. When accurate Vision is unavailable, the fast reader and conventional recognition can still provide review suggestions. A failed read of one image does not disable a healthy reader for the rest of the batch. Other systems default to conventional recognition. Turn hybrid off to restore conventional acceptance rules.

* **Live** reads the rotated frame at its original exposure first. A sufficiently clear title or other catalog evidence can go directly to individual review. For partial titles, the scanner can compare effect text among cards with the same printed ATK and DEF. It requires a matching title fragment and a clear lead over competing descriptions. It can recover an identity from an earlier frame when both the layout and artwork agree, even if the latest frame is blurry. An earlier frame cannot supply the printing. If the native live read misses the code, a contrast-enhanced version of the same photo can provide a print suggestion when another identity cue agrees. The retry never counts as a second observation or authorizes an automatic addition. Unresolved uploads may get an upside-down read. The conventional pipeline, including configured artwork checks, runs when needed. A weak nearest match alone leaves the identity unknown.
* **Single camera frames** can use locally cached DocTR when Vision is unavailable, running in fast mode, or missing a code or identity. The scanner can check a fragment of the title against up to three locally stored illustrations. It can also project a cropped card’s code strip from its visible artwork. These suggestions require individual review.
* **Installed languages** contribute titles by card ID in hybrid mode, regardless of the app language. The scanner reads local files on its worker and refreshes the title index when a file changes. A unique translated heading can suggest the language for review. A shared or conflicting name cannot establish a language.
* **Localized printings** require the physical code and a geometric match to local artwork. Modern EN, DE, FR, IT, SP (Spanish) and PT codes may use the same set prefix and number for a rarity comparison. A partial number requires a unique completion and an exact heading. Legacy E/G/F/I/S/P codes stay separate from modern and unmarked codes. A changed prefix or incompatible numbering leaves the print unresolved. Check the actual finish, language and edition before confirming. You can correct a comparison rarity manually. The scanner never transfers a reference variant ID across languages or automatically adds a translated suggestion.
* **Paired camera reads** use the selected DocTR reader and its locally cached weights on a settled upright pair. Each frame has its own heading and contrast-enhanced print strip read. The earlier frame cannot supply a missing code. A mismatched frame, a frozen image or another JPEG encoding of the same pixels cannot verify a pair. With an unreadable prefix, a partial title and a geometric match to one unique local artwork can suggest a name for review. A partial title alone cannot fill a corrected code.
* **Title and code confirmed on both frames** means both photos agreed on a high-confidence exact code and heading, with the primary heading independently read by accurate Vision. That confirmation fills the identity and code for review. Live mode also runs conventional verification for eligible new placements. An automatic add still needs the exact catalog variant, matching temporal finish evidence, ink and a complete English or German first-edition phrase, confirmed language and artwork, and no disagreement. Missing ink, possible copies, dim captures and multiple finishes stay in review on this path. Three consecutive native image errors put the failing Vision reader on a one-minute cooldown.
* **Catalog verification** is a second route for hands-free DocTR pairs, including when accurate Vision is unavailable. The scanner aligns both photographs to the same locally stored illustration, then reads the printed code and footer in their projected positions. An exact title or a similar title backed by an exact serial must agree. For standard English codes, both photos may complete a missing final digit only when the observed prefix and two digits leave one catalog printing. The scanner rejects competing codes, artwork variants and multiple rarities. An exposed lower card’s conflicting serial must be located below the projected card and the top card’s serial must be read separately.
* For this route the **catalog supplies the rarity**. The success notice distinguishes a read code from a partial code. A positive first-edition marker and the word Edition are required together. Blank ink cannot establish Unlimited. Dim frames stay in review. A possible copy can pass only if the immediately preceding capture from this page had a different verified identity and artwork. A skipped or unidentified placement breaks that chain.
* **Review prefill** shows the unique variant for a supported read code. When the code is unreadable and the local catalog lists a single printing, the editor marks the suggestion **Code not read**. Check the physical card, especially for missing reprints or languages. Language and edition remain unselected. Multiple finishes require an explicit choice.
* **Thorough live scans** run conventional recognition alongside the hybrid checks. If paired recovery cannot load the selected local reader, the placement stays in review without downloading weights. File uploads use thorough mode whenever hybrid is enabled.
* Review shows catalog suggestions, observed codes and disagreements. Check the original card, select its printing and rarity, then confirm the language and edition. Hybrid suggestions cannot be batch accepted. Unresolved catalog suggestions also require individual confirmation.

**Local Qwen** is optional and off each time you open the page. Enable it only with a trusted local OpenAI-compatible server running Qwen3-VL-2B-Instruct at `127.0.0.1:18093/v1/chat/completions` supporting structured JSON replies. This sends the unresolved image (including visible surroundings) and up to three candidate names to that process. Check its logging and retention settings. The scanner follows no redirects and supplies no tools. Only catalog matches can contribute suggestions. Model output never supplies a printing or authorizes an add. A request can add up to six seconds to a scan. After failure the scanner backs off for 30 seconds.

The readers add no image archive. Existing raw and debug save settings still apply. Camera presence, stability and duplicate checks run before recognition on original pixels. If a dim frame never triggers, improve lighting or use a manual capture.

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
| **Tier 1** | **Fast Local Identification** | Runs vectorized cosine-similarity art search against the memory-mapped art index alongside single-pass targeted ROI OCR (`roi_set_id`, `roi_name`, `roi_desc`), multi-frame rarity/edition/language analysis, and O(1) DB scoring. |
| **Tier 2** | **High-Accuracy Verification** | Triggered **only** when Tier 1 confidence or margin is below threshold. Applies LAB L-channel CLAHE contrast enhancement, shifted multi-crop ROI OCR, optional secondary OCR engine (`doctr` / `easyocr`), and ORB artwork verification. |
| **Tier 3** | **Optional Async VLM Fallback** | Pluggable `FallbackRecognizer` protocol (`src/services/scanner/fallback.py`). Defaults to `DisabledFallbackRecognizer` (100% offline, zero downloads). Optional local (e.g., MLX/Ollama) or explicitly opted-in adapters can enrich unresolved review-queue items asynchronously without ever blocking live capture. |

### Evidence used for automatic acceptance

The scanner compares the two best distinct artwork IDs. A YOLO score below 0.90 or a gap below 0.06 can suggest a card for review but cannot confirm it. When a scan is unresolved, ORB checks local references for geometrically consistent features across the artwork before running more OCR. The scanner can reuse existing index vectors while adding newly available images on index load.

Set-code format and catalog membership help rank OCR readings. The original OCR confidence must reach 70% for automatic acceptance. Conflicting codes, passcodes, exact names or incompatible artwork go to review. Thresholds are heuristics, not estimates of real-world accuracy.

### Final verification

Both tiers use the existing independent artwork check before accepting a printing. It compares all available candidate artworks at both orientations. It can confirm an identity while leaving the printing in review. The scanner stores normalized reference vectors in memory-mapped NumPy files with an `art_index.json` manifest.

---

## 4. Continuous hands-free scanning

1. **Placement**. Keep the camera tab visible. The browser samples fresh video frames at least 55 ms apart, with a 75 ms timer as a fallback. It compensates for small exposure changes and waits for three still samples near peak focus. Gaps over 350 ms restart settling and show a warning. A background tab may miss cards.
2. **Capture**. The browser sends the two most recent settled frames as one scan before the user swaps cards. The worker aligns the earlier frame using nine artwork regions and discards it if the images disagree. The latest frame supplies the OCR reading. When the earlier sample is misaligned or a duplicate, the live hybrid DocTR reader uses only the latest frame and requires individual review.
3. **Replacement**. After two high-motion ticks or a sustained picture change, the browser proposes a settled frame. The server aligns the center of the image with the last accepted placement and checks local texture. This keeps small movements, reflections and exposure changes from counting as new placements. The browser allows new proposals 650 ms apart. The server applies a 550 ms cooldown. Soft focus or cooldown retries wait 300, 450 and 700 ms. A full queue backs off for 750, 1500 and 2500 ms. A rejected request leaves the previous placement intact.
4. **Same artwork and additional copies**. Reprints can share artwork across languages, sets and rarities. To count another copy, leave the reticle clear over a plain surface for about a second before placing it, or press **F** once. Stack mode can send uncertain replacements to review. A repeat after removal or consecutive identical recognized card IDs requires individual confirmation. A matching image stays locked even in stack mode. The **Capture & Scan** button shares the placement check while hands-free is enabled.
5. **Slot Tracking (`SessionSlotTracker`)**: Automatically increments binder page/slot labels (e.g., `Binder 1 / P1-S1` → `P1-S2`) with rewind support on undo.

---

### Capture speed and recognition backlog

Aim for one card every 1–2 seconds. Wait for the queued message before swapping. Recognition may take several seconds longer, especially with thorough mode or local Qwen enabled. The live counters distinguish captured placements, processed results, skipped attempts and items awaiting review. A skipped attempt may still succeed on retry. Pause swapping if five or more placements are outstanding and keep the page open until they finish. If retries run out, check the queue before presenting a missed card again.

The capture queue holds up to 128 requests by default. Review caches up to **64 thumbnails** in memory. Saved scan frames remain available after eviction, reload and restart.

### Dim captures and recovery

The browser compensates for low light when measuring edges. A dark interval alone cannot confirm that the card was removed. Use **F** for an extra copy when the empty surface is too dark. A new picture during a retry returns to the normal capture cadence.

The server checks spatial contrast and fine detail on the original camera frame before rotation. When those checks support a dim card below the normal sharpness cutoff, or the browser needed exposure compensation to detect it, the card goes to **manual review**. It cannot be accepted in bulk. A placement that passed the gate but failed recognition also appears in review, where you can identify it from the session preview or discard it. Blank and severely blurred frames still need a new capture.

The camera status shows queued and skipped proposals, pending reviews, the last gate decision and sharpness. Sharpness is the variance of the Laplacian within the reticle, both at a standard 480-pixel width and at the native capture resolution. Debug Lab also reports luminance and the ratio of fine detail to gradient energy. Gate logs contain diagnostic numbers and reasons. If a frame cannot be saved, the review item is still queued and the scanner warns you.

## 5. Multi-Frame Rarity, Edition, Language & Alt-Art Recognition

### Reviewing a set code with several rarities

When the same card and exact printed set code have multiple catalog variants, the scanner sends the item to individual review. **Check first** shows a visual suggestion when available. Choose **Printing** to select a specific catalog row, including its artwork and variant ID. Confirm language and edition before applying the override. Changing the code clears the selected rarity and IDs. If the catalog only has placeholders, type the actual rarity manually. The local queue keeps the suggestion and the confirmed choice separately.

If the hybrid reader identifies a single-art card but cannot read its set code, choose the printing that matches the physical card. Finish hints appear only for that code. A visual hint never selects a rarity automatically. Changing the printing resets the edition choice.

The hybrid and conventional workers align the original frame to locally cached artwork using OpenCV SIFT. This step performs no downloads. It checks for repeating diagonal sparkles, whether they appear confined to the artwork, and whether warm lettering accompanies fine regular texture or a smooth highlight. Foil patterns depend on lighting and angle. Tilt the card under diffuse light and inspect the frame, lettering and surface before choosing. A shared visual family may have more than one suggested rarity. All catalog choices remain accessible, including finishes the detector cannot identify.

Missing images, uncertain alignment, conflicting evidence, multiple artworks, weak light or glare can leave the suggestion blank. Visual inspection cannot distinguish Common from Short Print. Suggestions never count as another exposure or enable automatic or bulk acceptance. The scan API preserves its ranked candidates with the ambiguity flag for explicit selection.

### Conventional burst classifier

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
* Extracts per-frame and temporal features across a short burst (two frames in hands-free mode, up to five in the worker): specular highlight centroid travel, 96×96 directional FFT ratios (diagonal Secret Rare crosshatch vs. cardinal texture), LAB chroma/luminance variance across `roi_art`, `roi_name`, and outer border strips.
* **Database-Constrained Resolution (`constrain_with_db_rarities`)**:
  * **Single-rarity printing**: If the matched set code only exists in one rarity in the database, the printing resolves deterministically without guessing.
  * **Multi-rarity printing (e.g., `RA01` / Rarity Collection sets)**: The classifier can nominate a tier **only** when `frame_count >= 2`, top probability `>= 0.95` (`DEFAULT_TAU_CONF`), and margin over runner-up `>= 0.45` (`DEFAULT_TAU_MARGIN`).
  * The winning visual tier must also lead before catalog filtering with at least half the total probability. A localized change in name brightness, artwork color or border color must exceed the background change by at least four LAB units in temporal standard deviation. Flat bursts and visual Common predictions stay in review for mixed-rarity printings.
  * **Single-frame safety guard**: Multi-rarity sets never auto-accept from a single frame—they always route to the Review Queue.
* **Optional Local Calibration**: Users can calibrate a temperature-scaled `CalibratedLogReg` model to their specific webcam and lighting setup, saved locally to `data/rarity_calibration.json`.

### Edition, Multilingual Language & Constrained Alt-Art
* **Edition Detection**: Inspects both pre-Series 9 (`ROI_1ST_ED_LEGACY` below the art box) and Series 9+ (`ROI_1ST_ED_SERIES9` along the bottom-left strip) for localized `1st Edition` and `Limited Edition` tokens (`1st`, `1. Auflage`, `1re Édition`, `1a Edizione`, `1a Edición`, `1ª Edição`, `Limited`, etc.), falling back to ink-ratio heuristics when OCR text is faint.
* **Language Detection**: Parses Set Code regional prefixes (`EN`, `DE`, `FR`, `IT`, `ES`, `PT`, `JP`, `KR`, `E`/`G`/`F`/`I`/`S`/`P`) first, with a pure-Python character-trigram fallback (`CharTrigramLangFallback`) over `EN`/`DE`/`FR`/`IT`/`ES`/`PT` when the set code lacks a region tag.
* **Constrained Alt-Art Matching**: When a card has multiple artworks in the database, `match_alt_art_multiframe` scores `roi_art` descriptors strictly against the candidate artwork set for that card ID and routes close ties to the Review Queue.

---

## 6. Non-Blocking Uncertainty Review Queue

Instead of halting live scanning with modal popups, any scan with `ambiguous_rarity`, `ambiguous_art`, `ambiguous_variant`, or `low_confidence` is enqueued in `ReviewQueueService` (`src/services/review_queue.py`) and persisted atomically to `data/review_queue.json`.

### Confirming a scan

Compare the photo with the detected title and the **Catalog match** beside it. When a single matching print and language are known from the printed code, choose the edition and press **Accept**. Check any possible duplicate warning before adding a second copy.

If the scanner only read a title, or readings disagree, explicitly confirm the suggested printing or choose the correct code, rarity and artwork in **Printing**. A language marker on a confirmed code supplies the language. Choose it separately for unmarked codes. **Info** shows the scan evidence. If the suggested identity or printing is wrong or missing, open **Manual Search / Override Picker** to correct it. Confirmations use the normal review queue and can be undone.

### Inspecting review frames

**Latest frame** clears filters and jumps to the newest pending camera capture with a saved image. Click or tap the picture, or focus it and press **Enter** or **Space**, to open the full uncropped camera frame. Use **Actual size** or **2×** and scroll to check small text. Catalog artwork stays separate. Older entries without a saved capture show an unavailable frame.

Only scans and uploads queued for review save a JPEG in `data/review_queue.json.frames/` (up to 1920 pixels on the long side and 1 MiB per item). This includes the surroundings in the frame. The folder is private to the scanner host and never served as a public image directory. Because of the surroundings, a backup has only the photos of cards that still wait for a decision, and the backup window says how many; photos of finished cards never leave the host. Users with access to the shared review queue can inspect the images. Keep the queue file together with this folder when moving it privately.

Use **Discard** to remove the whole item from pending review. **Undo Last** restores the item and its picture. **Delete completed frames** clears images for committed, skipped and discarded scans. Purging completed items also removes their images. Images remain available for undo until deleted. Image deletion is permanent and leaves the review decisions intact.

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
* **Art Index Rebuild**: Click **Index Images** to build or refresh the on-disk index from `data/images`.
* **Visualizations**: Inspect the raw capture, `600×875` perspective warp, and ROI overlay boxes (`roi_name`, `roi_art`, `roi_set_id`, `roi_1st_ed`).

### Common Issues
* **Repeated Review Queue routing on foil sets**: This is intentional safety behavior when lighting is flat or single-frame mode is active. Use diffused angled light, enable multi-frame burst capture, or calibrate `data/rarity_calibration.json` for your webcam.
* **No card detected / Tier 0 rejection**: Ensure high contrast between the card border and desk surface, or switch Preprocessing Mode to **Classic (White BG)** or **YOLO**.
* **Art Match unavailable**: Run **Index Images** in Debug Lab to generate `art_index_yolo.npz`.

## Private field recording on a development Mac

This diagnostic is off by default. On the Mac running the scanner, opt in by creating
`~/.openyugi-field-preview` as a private directory owned by the scanner user with
mode `0700` (`mkdir -m 700 ~/.openyugi-field-preview`), then reload the scan page.
Use an authenticated scanner session over a trusted, secure connection. Camera access
still requires the browser's permission. Recording uses the same scanner connection
and adds no upload or download endpoint.

* **Share scanner video with Mac** updates just the latest JPEG for up to 60 minutes, at native
  resolution up to 1920×1080 with compression adjusted to fit the connection.
  Stop sharing to remove that frame.
* **Record scanner on Mac** independently saves a video-only camera stream plus
  the original JPEGs submitted by this page. Start the camera first. Aim for
  1080p at 15–30 fps. Actual resolution and rate depend on the camera and browser.
  Keep private material out of view. Capture can continue in a background tab,
  where browsers can throttle or suspend the stream.
* **Stop recording** drains the encoder and pending video. Wait for **Saved**
  before closing. A disconnect, full disk, stalled connection or failed encoder
  can leave an incomplete run with `camera.partial`. Continue scanning normally
  and check the status before starting another run.

One recording runs at a time for up to 30 minutes. Budget 4 Mbit/s for the video
plus transfer overhead and scan JPEGs. Recording can end sooner at 2 GiB per run,
4 GiB across runs, or 1 GiB remaining disk space. Excess buffering stops recording
instead of delaying the scanner. Runs stay in
`~/.openyugi-field-preview/recordings/<session>/` until manually removed. Files
are private to the Mac user. Removing the preview or stopping preview sharing
does not delete recordings.

### Inspect and replay a run

The unrotated stream is in `camera.webm` or `camera.mp4`. In `events.jsonl`,
`start` and `chunk` include dimensions, scanner rotation and, when available,
source fps, displayed fps and encoder timecode. Displayed fps measures browser
playback and can drop in a hidden tab. Check encoded frames with
`ffprobe -count_frames -show_streams camera.webm`. Multiple transport chunks can
share one video blob timestamp. Use `browser_ms` minus the start value to align
captures, `previous_ms` for the preceding JPEG, and `epoch_ms` for the client wall
clock. Server timestamps and gate times are Unix seconds.

An `attempt` records the gate decision and reason for each submitted camera
capture, including rejects. The optional previous frame must belong to this run.
Join to `result` by `attempt_id` and `request_id`. Results can arrive after the
video ends. These are recognition outputs, not the final collection edits.
The optional `finish` object records visual signals, suggestions and the reason
separately from the scanner's rarity. It excludes the full OCR response.

Run locally from the checkout with scanner extras installed. Gate replay starts
fresh and only sees submitted attempts. Video replay needs Chrome and Node
Playwright and can also examine placements that never produced an attempt.
Use the rotation from the recording for the segment being tested.

```sh
python -m tools.scan_bench.replay_gate SESSION_DIR
python -m tools.scan_bench.replay_video SESSION_DIR/camera.webm --rotation 90
```

For a synthetic loopback transport check with Chrome, Node Playwright and
ffprobe, run `PYTHONPATH=. python tests/field_recording_browser.py`.
