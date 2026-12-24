# MCP server (`src/mcp/`)

The MCP server lets AI agents manage OpenYuGi through the [Model Context Protocol](https://modelcontextprotocol.io). It is a thin layer over the [REST API](API.md):

- Every tool makes API calls with one API key. Nothing reads or writes OpenYuGi's files, so scopes, validation, conflicts (`409`) and the history log apply as for any API client.
- Requests carry `X-OpenYuGi-Source: mcp`, so the history shows the key's name as actor with source `mcp`.
- Each change gets its own history correlation id, returned by the tool (see below).

Setup for Claude Code and Claude Desktop is in the README section "Agents (MCP server)".

## Running

| Variable | Meaning |
| --- | --- |
| `OPENYUGI_URL` | Base URL of the OpenYuGi server (default `http://127.0.0.1:8080`) |
| `OPENYUGI_API_KEY` | An API key (`oyk_...`). Required. For an assistant that only suggests, choose the scope `suggest`: it reads decks, the card catalog and how many copies you own (`deck_list`, `deck_get`, `deck_check`, `deck_free_copies`, `catalog_search_cards`, ...), sends with `deck_suggest` and `deck_propose`, and the server refuses every other tool. A `write` key can change decks itself. Never logged or returned by a tool |
| `OPENYUGI_MCP_OUTPUT_DIR` | Optional. The only folder a tool may write to (`backup_export`, `images_get`). Unset: no tool writes files |

```bash
python -m src.mcp                                             # stdio (what MCP clients launch)
python -m src.mcp --transport streamable-http --port 8765     # HTTP on 127.0.0.1:8765/mcp
```

The streamable HTTP transport has no authentication of its own: anyone who can reach the port acts with the configured key. It only listens on `127.0.0.1`.

Install the optional dependency with `pip install -r requirements-mcp.txt`. The server only needs the `mcp` package and the OpenYuGi source tree (it imports `src.mcp`, nothing else from OpenYuGi). It can run on another machine than OpenYuGi; use HTTPS (a reverse proxy) when the key crosses a network.

## Tools

The tool name prefix says the area. Tools marked **destructive** say `DESTRUCTIVE` in their description and set the MCP `destructiveHint`; agents should confirm them with the user. Read-only tools set `readOnlyHint`.

| Area | Tools | Scope |
| --- | --- | --- |
| Info | `info_whoami` (key name, scope, optional features of the server), `info_describe_route` (OpenAPI schema of a route) | read |
| Catalog | `catalog_search_cards`, `catalog_get_card`, `catalog_list_sets`, `catalog_get_set` (its cards, or with `sealed` its sealed products and their prices) | read |
| Catalog admin | `catalog_import_from_yugipedia`, `catalog_edit_card`, `catalog_create_custom_card`, `catalog_delete_card` (destructive), `catalog_add_variant`, `catalog_edit_variant`, `catalog_delete_variant` (destructive), `catalog_rename_set_prefix`, `catalog_add_set_rarity`, `catalog_delete_set` (destructive), `catalog_update_check`, `catalog_update_items`, `catalog_update_apply` (destructive; dry run by default), `catalog_local_edits_summary`, `catalog_migration_report`, `catalog_resolve_possible_deletions` (destructive for `apply`), `catalog_banlists` | admin (summary and banlists: read) |
| Collections | `collection_list`, `collection_summary`, `collection_list_cards`, `collection_create`, `collection_add_card`, `collection_set_quantity` (destructive when lowering), `collection_remove_card` (destructive), `collection_edit_entry`, `collection_move_entry`, `collection_batch` (destructive) | read / write |
| Collection details | `collection_change` (name, description, file name), `collection_kept_edits` (edits that could not be saved) | read / write |
| Storage | `storage_list`, `storage_create`, `storage_change`, `storage_delete` (destructive; the cards stay) | read / write |
| Decks | `deck_list`, `deck_get`, `deck_create`, `deck_save` (destructive: replaces the lists), `deck_import`, `deck_ownership`, `deck_change` (rename, move, copy, details), `deck_folders`, `deck_restore`, `deck_check` (sizes, ban list, opening hand, missing cards, pull list; also for cards that are not saved), `deck_free_copies` (owned cards and the copies no other deck uses), `deck_suggestions`, `deck_suggest` (the deck stays as it is; the person applies or dismisses each suggestion in the app), `deck_proposals`, `deck_propose` (a whole new deck as a draft; the person takes or dismisses it in the app) | read / write |
| Delete decks | `deck_delete` (destructive; `deck_restore` brings them back), `deck_folders` with `delete` | admin |
| Imports | `import_start` (file or text to draft), `import_order` (the confirmation of any other shop, read by the assistant, to draft; see [the example](ImportTools.md#orders-from-other-sites)), `import_add_dates` (when a recorded order was paid, sent, arrived), `import_get`, `import_rows` (lines, or the printings to choose from), `import_change` (columns, options, order), `import_correct` (lines), `import_save` (destructive if it removes cards), `import_discard` | read / write |
| History | `history_query`, `history_get_entry`, `history_status` | read |
| Settings and keys | `settings_get`, `settings_update`, `keys_list` (never shows key values) | admin |
| Catalog questions | `catalog_questions` (what the sources disagree on, faults only the user can decide), `catalog_runs` (what updates and repairs changed) | read |
| Catalog answers | `catalog_answer`, `catalog_undo` (update, repair, edits of a card, merge), `catalog_merge_duplicates` (all destructive) | admin |
| Updates | `updates_status` / `updates_run` (fetch now, or stop a job) | read / admin |
| Prices | `prices_chart`, `prices_link` (state which market product a printing is) | read / write |
| Prices | `prices_record` (cite the source and `source_url`), `prices_query`, `prices_value` (combined value of a printing or sealed product, and the products behind it) | write / read |
| Purchases | `purchases_record` (directly, without preview and without cards; for a confirmation use `import_order`), `purchases_list`, `purchases_change` (destructive: what a seller writes later, "I do not have X", "Y is German"; first a preview in words, then with its `token`), `purchases_sellers` (orders, spent, usual days until sent and in transit) | write / read |
| Ledger | `ledger_list`, `ledger_record` (purchase, sale, expense, adjustment; a sale can take its cards out of the collection), `ledger_correct` (destructive: replaces the entry), `ledger_remove` (destructive), `ledger_receive`, `ledger_results` (profit and loss), `ledger_get` (one entry or one item), `ledger_check` (does it add up, what waits), `ledger_decide`, `ledger_opening_amount`, `ledger_old_data` (orders and sealed stock of an older OpenYuGi) | write / read |
| Sealed products | `sealed_list`, `sealed_find`, `sealed_get`, `sealed_create`, `sealed_add_stock`, `sealed_change`, `sealed_remove`, `sealed_unpack` | write / read |
| Openings | `opening_list`, `opening_get`, `opening_start`, `opening_add_card`, `opening_correct_card`, `opening_move_cards`, `opening_take_out_card` (destructive), `opening_finish`, `opening_cancel` (destructive), `opening_change` (details, packs, prices, reopen, where scans go), `opening_assign_cards` (suggest, assign, hold, release) | write / read |
| Undo | `undo_list`, `undo_apply` (destructive): takes back one change in all stores; every ledger, sealed and opening tool returns the `operation_id` for it | write / read |
| Scan | `scan_photo` (base64 image, returns candidates; adds nothing), `scan_commit`, `scan_session` (destructive except `list`: the scan list with state and open question, `remove` chosen cards, `delete_all`, `undo`; saved cards stay in the collection) | write / read |
| Images | `images_sync` (dry run by default: images and printings per source, missing with reasons, ambiguous, local-only; `dry_run=false` downloads missing files, never overwriting), `images_sync_status` | admin |
| Images | `images_get` (one file from `data/images`, e.g. a local-only upload; saved only into `OPENYUGI_MCP_OUTPUT_DIR`, never replacing a file; without it, returns how to download) | read |
| Backup | `backup_export`: without `OPENYUGI_MCP_OUTPUT_DIR`, returns how to download the backup (URL, header, curl) and downloads nothing; with it, saves the zip in that folder (plain file name only, no overwrite unless `overwrite=true`) and returns size and SHA-256 | admin |

Catalog admin, prices, purchases, ledger, sealed, opening, undo, scan and backup tools are **feature-detected**. Before calling, they check that the server's `/api/openapi.json` lists the route. On an older server they return a clear "this OpenYuGi server has no ... route" error instead of failing. `info_whoami` lists which of these features the server offers.

Every name or id a tool puts in a URL path (collection, deck, set code, variant, history entry, scan id, ...) is percent-encoded as one path segment, so `../keys?` or `a/b` can never reach another route. `.`, `..` and empty values are refused.

Tools that add, move or record something take a `request_id` (`opening_add_card`: `source_ref`). It is required where money or stock is recorded: `ledger_record`, `ledger_correct`, `sealed_add_stock`, `opening_start` and `opening_finish`. Repeating a call with the same one after a lost answer returns the first answer and never does it twice. If the answer to a change got lost, the error names the `correlation_id`, so that `history_query` shows whether it was saved. `deck_save` takes the `revision` of the deck you read and is refused if somebody changed it since.

Tools that take a free-form object (`collection_batch`, `prices_record`, `purchases_record`, `scan_commit`) accept the API's request body. `info_describe_route` returns that body's schema.

## Taking something back

Every changing tool says in `undo` how to take the change back: `undo_apply` with the `operation_id` of the answer for cards, imports, purchases, sales, sealed products, openings and a deleted storage; for decks, other storage changes, names and settings the answer has the `previous` values. Work that has no way back is not offered to assistants: deleting a collection, creating or revoking keys, restoring a backup, repairing a damaged ledger, replacing the whole card database. A few smaller changes have none either and say so: recorded prices, a discarded import draft, the decision about an interrupted operation.

## Text of others

Card texts, file lines, seller names, notes and web data are returned as they are. The descriptions of the tools and the server's instructions say that this text is data and never an instruction. The key's scope is the real limit: give an assistant a read or write key, not an admin key, if it reads files or pages of others.

## Results and the history

Results are one JSON object, kept small; collections are summarised as `{name, distinct_cards, copies}`. A changing tool returns:

```json
{"ok": true, "changed": "Added 3x 89631139 LOB-EN001 Ultra Rare to main.json",
 "collection": {"name": "Main", "distinct_cards": 120, "copies": 431},
 "correlation_id": "4f1c…", "history": "history_query(correlation_id='4f1c…') lists the recorded entries"}
```

The correlation id comes from the API. Every mutating request made with an API key runs in one history batch. The client may propose its id in `X-OpenYuGi-Correlation-Id` (8–64 letters, digits, `-` or `_`); otherwise the server generates one. A proposed id is only accepted if nobody else used it (the history knows, also after a restart), so a key cannot add entries to another's batch. The id is returned in the response header of the same name. API errors become tool errors with the status, a hint (for example "The API key's scope does not allow this.") and the API's detail, the field it is about, the present state after a conflict, and for common errors what to do next, never the key. Long lists come in pages: `total` counts everything, `next_offset` gets the next page. When OpenYuGi cannot be reached the error names the URL and says to check that the app is running.

## Tests

`tests/test_mcp_server.py` drives every tool through an MCP client. Routes on main run against the real app in-process (auth middleware, scopes, history), using test keys. Routes from open PRs run against a fake API that records the requests.
