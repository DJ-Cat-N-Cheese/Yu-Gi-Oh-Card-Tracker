# What the older pages do and where it is now (G2)

Status "page": built and tested in the browser (Es = `web/e2e/scan/scan.spec.ts`, Er = `web/e2e/scan/review.spec.ts`, against a stand-in for the recognition). "server": route and test exist, the page does not use it yet. S = `tests/test_scan_session.py`, R = `tests/test_review_desk.py`, V = `tests/test_scan_saving.py`, A = `tests/test_scan_session_api.py`.

## Scan (`src/ui/scan.py`)
| Older function | New | Status | Test |
|---|---|---|---|
| `handle_hands_free_frame`, `trigger_live_scan`, `_submit_camera` | `POST /scan/captures` | page | S pictures, A, Es laid down one after the other |
| `_gate_frame` (blur, same card, cooldown) | scanner core; result in `capture.done` | page: words in the camera line | S, Es without a live camera |
| `force_copy_scan` | `force` in `meta`, or `POST /scan/items/{id}/copy` | page: One more copy, key F | S one more copy, Es one more copy |
| `handle_scan_result`, `on_card_confirmed` | `ScanSession` | page | S what counts as certain, Es laid down |
| `render_scan_queue`, `delete_queue_item` | `pictures` of the session, `POST /scan/captures/{id}` | page: Look, To Review, Read again, Discard | S discarded, A, Es without a live camera |
| `toggle_pause`, `toggle_hands_free_pause`, `toggle_chime`, `on_hands_free_toggle`, `save_settings` | `PATCH /scan/session` | page: Pause, key Space (also after a button was pressed with the mouse); settings | S, A, Es one more copy, Space pauses |
| `on_auto_slot_toggle`, slot tracker | `auto_slot` | page: New cards; the next page and slot stand under the title, those of a card in its row | S undo, `test_scan_undo.py`, Es page and slot |
| `load_recent_scans`, `save_recent_scans` | `session.json`; `scans_temp.json` is taken over once | page: the older cards are asked about | S restart, older pages, question not tested in the browser |
| `apply_scan_filters`, sort, pages | search and four sorts in `GET /scan/items`; the page filters by type, attribute, race, archetype, set, rarity, category, language, condition, searches in the card text and sorts by date, name, set code, rarity and copies, both ways; the order is remembered | page: `/scan/session` | A, Es the list, `list.test.ts` |
| `process_batch_update`, `process_batch_remove` | `POST /scan/items/batch` | page | S, A, Es the list |
| `open_single_view_collection`, `reduce_collection_card_qty`, `remove_card` | `PATCH /scan/items/{id}`, batch `remove` | page: Change | A, Es the list |
| `undo_last_action`, `undo_recent_scan` | `POST /scan/session/undo` | page: Undo, key Z; only what was done on this device, a save included | S undo, `test_scan_undo.py` (random sequences), Es one more copy, Undo takes back the save |
| `commit_cards` | `POST /scan/session/commit` | page: Save N cards | V, A, Es saved, lost answer, changed meanwhile |
| `undo_add_all` | undo of the operation | page: Undo in the message | V, Es saved |
| `clear_session` | `DELETE /scan/session` | page: Clear in the menu | S clear, not tested in the browser |
| `export_scans` | `GET /scan/session/export` | page: Export in the menu | A, not tested in the browser |
| Language, condition, storage and edition for new cards | `defaults`, `same_for_all` | page: New cards; remembered | S, A, Es page and slot, new cards |
| Hands-Free | `hands_free` | page: scan settings, Take picture | A, no browser test for off |
| Stack mode | `stack_mode` | page: scan settings; the same card again is asked about | S, Es the same card scanned again |
| Picture of the scan beside the card | `card_url` | page: Look and change | Es a ready card can be compared |
| Camera list, start, stop | page; `POST/DELETE /scan/session/camera` decides who sends | page | S one device, Es one device, blocked camera; a real phone is not tested |
| `open_single_view_collection`: number of copies, add and subtract | `more_copies` in `PATCH /scan/items/{id}`; to subtract: Remove, also for several | page: Look and change, "More copies of it"; Review: Copies, up to 100 | S more copies, Es thirty equal cards |
| `_ensure_global_variant_exists` | after saving, `add_card_variant(origin="scan")`: own entry "from a scan, not confirmed" | page: said below the form for a missing printing | V catalog, `test_catalog_overlay.py`, Er a printing the catalog lacks |
| `save_settings`, second part: reading mode, thresholds, overlay time | lab | open (with the lab) | |
| `save_raw_scan` (whole camera pictures) | `keep_camera_pictures`; stays in the backup, the setting says so | page: Scan settings | V, not tested in the browser |
| Lab, labels, benchmark, uploads for debugging | advanced screen | open (hand-back 2) | |

## Review (`src/ui/components/uncertainty_review.py`)
| Older function | New | Status | Test |
|---|---|---|---|
| `get_visible_items`, filters, search | `GET /review/items` | page | R search, Er skipped |
| `accept_candidate`, `apply_manual_override`, `_accept_scan_choice` | `POST /review/items/{id}/resolve` | page: This one, keys 1 to 9, Search by hand | R, Er an answer, by hand |
| `_choose_artwork`: choose one | `image_id` in the answer | page: asked after the printing | R artwork, not tested in the browser |
| `_choose_artwork`, `review_artwork.py`: own reference picture | `POST /db/cards/{id}/artworks` (file or link, JPEG, PNG, WebP, GIF, 15 MB): a printing of its own, the other artwork stays | route; the button belongs to the card page (G1) | `test_pictures_api.py` |
| the same with an artwork the card has already | `POST /db/cards/{id}/variants` with `image_id` | route; card page (G1) | |
| `skip_focused`, `discard_focused`, `undo_last` | `skip`, `discard`, `POST /review/undo`; new: `reopen` | page: Skip S, Discard, Undo Z | R, A, Er skipped, several |
| `batch_accept_high_confidence`, `batch_discard_selected`, `_on_batch_resolve_selected_click` | `POST /review/batch` | page: Accept, Select several | R, Er equal cards; Accept only R |
| `_render_groups_view`, `_discard_group` | `GET /review/groups`, batch | page: The same answer for all N of this card | R, Er equal cards |
| `_inspect_frame`, `_jump_to_latest_frame` | `GET /review/items/{id}/frame` | page: Zoom, How this was recognized; Latest scan in the menu | A private, Er keys |
| `_delete_completed_frames` | `DELETE /review/frames?completed=true`; skipped ones keep theirs | page: menu, asks first | R, not tested in the browser |
| `handle_keydown_event`, `move_focus` | page | page: arrow keys, J, K, 1 to 9, Enter (what is put first), Delete (discard), S, Z, Esc | Er an answer (1), keys |

New: the edition is asked once per session (`counts.asks_edition`, `same_for_all.first_edition`), on the scan page and in Review. It completes a card only if its picture supports it; otherwise it is the first answer, and one press confirms the whole card. S what is said for all, Es the edition is asked once, Er asked once, one press, a mixed pile.

## Import (`src/ui/import_tools.py`)
Asked for by the inventory for the switch (L4), all five there: own column choice with presets; target of orders; filling in empty purchase fields; report of lines that were not understood; undo of an import.

Ei = `web/e2e/import/import.spec.ts`, P = `tests/test_import_orders_api.py` (the cases of `tests/test_purchase_import_e2e.py` against `POST /imports`), D = `tests/test_import_drafts.py`, O = `tests/test_operations.py`, W = `web/src/areas/import/words.test.ts`.

| Older function | New | Status | Test |
|---|---|---|---|
| `handle_upload`, `handle_paste_parse`, `process_json`, `stage_bytes` | `POST /imports`: a stored draft, also after a restart | page: Import, drop a file or paste text | D, Ei a file, text |
| `reparse_csv`, column mapper, presets | `csv` in `PATCH /imports/{id}` | page: Columns, the first rows show what a choice means | D, Ei columns |
| `refresh_dry_run`, step 2 summary | `preview`, `saves`, `GET /imports/{id}/rows` | page: Before you save; every row with search, filters, sort | D, Ei rows |
| target collection (also of an order), new collection, default storage, storage policy and remap | `options` | page: Save to, More options | D, Ei a file; new collection: Ei; remap not tested in the browser |
| modes add, replace, subtract; warning | `options.mode`, `GET /imports/{id}/removals` | page: What to do; "View what goes" names every stack | D, Ei replacing |
| `set_backfill_overwrite`, `commit_backfill`: empty purchase prices and dates | mode `prices_only`, `overwrite_prices` | page: Only prices and dates; the switch also replaces what is there. Not taken over: recording the order as a purchase at the same time, because the ledger would count the copies twice | P, Ei an order for cards that are there |
| `is_purchase_import`, `records_order`, `set_order_field`, purchase panel | `order`, `record_purchase`, `arrived` | page: the order with its sums, details, postage and fees | D, Ei an order |
| `handle_review_resolved`, `handle_review_undone` | `PATCH /imports/{id}/rows/{row}` | page: printings as buttons, Find the card, New product, Leave out | D, Ei rows, an order |
| `commit_import` | `POST /imports/{id}/commit`: one operation or nothing | page: the button says how many copies | O, P, Ei lost answer, changed meanwhile |
| `undo_last_import` | `POST /undo` | page: Undo in the message, on the import and in the list | O, P, Ei undo, two devices |
| `download_unparsed_report` | rows of the statuses `unread`, `needs_decision`; `ignored_lines` | page: Open rows as a file, Lines without an article | D, Ei open rows |
| `handle_merge` (two collections into a third) | with the collections, see `PARITY-g1.md` | not part of the import page | |

New: a price that can be read in two ways is left open and asked, in the file and in the field; several rows are changed together; copies that never came; damaged imports can be thrown away.

| Concept | Where on Import | Test |
|---|---|---|
| 2, 17 | options and details folded; 200 rows at a time | Ei |
| 3, 21 | "Import 4 copies", "Which price?", "Not found" | W, Ei |
| 5 | numbers of rows at once, one after the other; saving waits for the server | Ei fast changes |
| 7, 8 | the kind of the file is recognized; collection from last time | Ei |
| 9, 10 | amounts and dates as people write them, unclear ones asked | Ei a price, `reading.test.ts` |
| 11 | everything before saving can be looked at; Undo after it | Ei |
| 12 | dropping a file | Ei through the file field only |
| 13, 20 | search and part stand in the address | Ei rows |
| 15 | nothing matches; no columns; damaged | Ei damaged |
| 18, 19 | one main button; card pictures and artworks | screenshots |

## The 21 concepts (design/ux-rules.md) on Scan and Review
| Concept | Where | Test |
|---|---|---|
| 1 Microinteraction | thin frame at once, green or amber frame on the result | `signals.test.ts` |
| 2 Progressive disclosure | the question first; Change, Search by hand, How this was recognized; scan settings behind one button | Er |
| 3 Microcopy | "Save 26 cards", "Yes, one more copy", "Unlimited, please check" | Es, Er |
| 4 Signifier | "This one" button below every choice, not only the picture | Er |
| 5 Optimistic UI | settings at once; saving and answering wait for the server, with a busy button | Es, Er lost answer |
| 6 Skeleton screen | camera area, rows and value in final size | read; no layout shift measured |
| 7 Perceived performance | "seen" before the name; the next question is loaded ahead | A; not measured |
| 8 Smart defaults | collection, storage, condition from last time; the most likely printing first; never rarity or edition | S defaults, R never preselected |
| 9 Inline validation | set code and rarity of a missing printing | Er a printing the catalog lacks |
| 10 Forgiving format | set codes in lower case, without hyphen, with a space | R as people type it, `setCodes.test.ts`, Er |
| 11 Reversibility | Undo after every step, also after an edition that was said for all; a save through its operation | S, R, V, Es, Er |
| 12 Direct manipulation | open: swiping a session row needs a shared part; the menu does the same | |
| 13 Spatial continuity | Review keeps list and filters while answering; address holds card and filter | Er |
| 14 Haptic feedback | pulse, sound and words, two switches | `signals.test.ts`; not on a phone |
| 15 Empty state | nothing scanned, nothing matches, nothing to review, only skipped left, failed | Es, Er |
| 16 Contextual help | one sentence where all editions are asked for | Er |
| 17 Chunking | six choices first, then "Show all 14"; kinds as chips | not tested in the browser |
| 18 Visual hierarchy | one main button: Save, or the most likely printing | screenshots |
| 19 Recognition over recall | own picture beside catalog pictures, also for ready cards; artworks as pictures | Er, Es |
| 20 Wayfinding | `/scan`, `/scan/session`, `/review?card=` | Es, Er |
| 21 Scent | "Review 7", "12 more", "Look at 4 cards and save" | Er |
