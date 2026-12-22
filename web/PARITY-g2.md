# What the older pages do and where it is now (G2)

Status "server": route and test exist, the page is not built yet. S = `tests/test_scan_session.py`, R = `tests/test_review_desk.py`, V = `tests/test_scan_saving.py`, A = `tests/test_scan_session_api.py`.

## Scan (`src/ui/scan.py`)
| Older function | New | Status | Test |
|---|---|---|---|
| `handle_hands_free_frame`, `trigger_live_scan`, `_submit_camera` | `POST /scan/captures` | server | S pictures, A |
| `_gate_frame` (blur, same card, cooldown) | scanner core; result in `capture.done` | server | S |
| `force_copy_scan` | `force` in `meta`, or `POST /scan/items/{id}/copy` | server | S one more copy |
| `handle_scan_result`, `on_card_confirmed` | `ScanSession` | server | S what counts as certain |
| `render_scan_queue`, `delete_queue_item` | `pictures` of the session, `POST /scan/captures/{id}` | server; waiting and unread pictures, with undo | S discarded, A |
| `toggle_pause`, `toggle_hands_free_pause`, `toggle_chime`, `on_hands_free_toggle`, `save_settings` | `PATCH /scan/session` | server | S, A |
| `on_auto_slot_toggle`, slot tracker | `auto_slot` | server | S undo, `test_scan_undo.py` |
| `load_recent_scans`, `save_recent_scans` | `session.json`; `scans_temp.json` is taken over once | server | S restart, older pages |
| `apply_scan_filters`, sort, pages | search and four sorts in `GET /scan/items`; the page filters by type, attribute, race, archetype, set, rarity, category, language, condition and sorts by quantity | server; page open | A |
| `process_batch_update`, `process_batch_remove` | `POST /scan/items/batch` | server | S, A |
| `open_single_view_collection`, `reduce_collection_card_qty`, `remove_card` | `PATCH /scan/items/{id}`, batch `remove` | server | A |
| `undo_last_action`, `undo_recent_scan` | `POST /scan/session/undo` | server | S undo, `test_scan_undo.py` (random sequences) |
| `commit_cards` | `POST /scan/session/commit` | server | V, A |
| `undo_add_all` | undo of the operation | server | V |
| `clear_session` | `DELETE /scan/session` | server | S clear |
| `export_scans` | `GET /scan/session/export` | server | A |
| Camera list, start, stop | page; `POST/DELETE /scan/session/camera` decides who sends | server | S one device |
| `_ensure_global_variant_exists` | after saving, `add_card_variant(origin="scan")`: own entry "from a scan, not confirmed" | server; page shows `new_printing` | V catalog, `test_catalog_overlay.py` |
| `save_settings`, second part: reading mode, thresholds, overlay time | lab | open (with the lab) | |
| `save_raw_scan` (whole camera pictures) | `keep_camera_pictures`; stays in the backup, the setting says so | server; text open | V |
| Lab, labels, benchmark, uploads for debugging | advanced screen | open (hand-back 2) | |

## Review (`src/ui/components/uncertainty_review.py`)
| Older function | New | Status | Test |
|---|---|---|---|
| `get_visible_items`, filters, search | `GET /review/items` | server | R search |
| `accept_candidate`, `apply_manual_override`, `_accept_scan_choice` | `POST /review/items/{id}/resolve` | server | R |
| `_choose_artwork`: choose one | `image_id` in the answer | server | R artwork |
| `_choose_artwork`: own reference picture, new artwork for a printing | artwork route of the card page (G1) | open: needs G1 | |
| `skip_focused`, `discard_focused`, `undo_last` | `skip`, `discard`, `POST /review/undo`; new: `reopen` | server | R, A |
| `batch_accept_high_confidence`, `batch_discard_selected`, `_on_batch_resolve_selected_click` | `POST /review/batch` | server | R |
| `_render_groups_view`, `_discard_group` | `GET /review/groups`, batch | server | R |
| `_inspect_frame`, `_jump_to_latest_frame` | `GET /review/items/{id}/frame` | server | A private |
| `_delete_completed_frames` | `DELETE /review/frames?completed=true`; skipped ones keep theirs | server | R |
| `handle_keydown_event`, `move_focus` | page | open | |

## The 21 concepts (design/ux-rules.md), as far as the server carries them
The pages add their own rows. All others: open until the pages are built.

| Concept | Where | Test |
|---|---|---|
| 5 Optimistic UI | does not apply to saving scans: only the answer of `commit` says "saved"; `operation_pending` is a state of its own | V |
| 7 Perceived performance | `POST /scan/captures` answers as soon as the picture is stored ("seen"); the name follows as `item.changed` | A |
| 8 Smart defaults | collection, storage, language, condition stay in the session; rarity and edition are never preselected | S defaults, R never preselected |
| 10 Forgiving format | set codes in answers: lower case, no hyphen, spaces | R as people type it |
| 11 Reversibility | every step can be undone, one after the other; each change answers with its own `undo_id`, so "Undo" never takes back a card scanned since; clearing needs no question; a save through its operation | S, R, V |
| 14 Haptic feedback | `sound` and `vibration` are two settings | A |
| 17 Chunking, 21 Scent | counts per question and source, groups, number of cards to save | R, A |
