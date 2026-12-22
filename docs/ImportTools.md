# Import Tools

Import Tools allow you to bring external data into OpenYuGi.

![Import Tools](images/import_tools.png)

## 1. Import Manager
Supports importing from:
- **JSON Backup**: Restore a collection file previously exported from OpenYuGi.
- **Cardmarket**: Import a list of cards from a Cardmarket export (PDF or Text).

### Modes
- **Add to Collection**: Increases quantities of existing cards or adds new ones.
- **Subtract from Collection**: Decreases quantities (useful for removing a sold list).

### Procedure
1. Select the **Target Collection**.
2. Choose **Source Type** and **Mode**.
3. Upload the file.
4. **Review**: The system will parse the file and show a summary:
   - **Ready to Import**: Clean matches.
   - **Ambiguous**: Cards needing manual resolution (e.g., matching names but unknown sets).
   - **Failures**: Rows that could not be understood.
5. Click **Import** to finalize.

## 2. Merge Collections
Combine two collections into a new file.
- Select **Collection A** and **Collection B**.
- Enter a **New Name**.
- Click **Merge**. The new collection will contain the sum of quantities from both sources.

## 3. Import drafts (API)
`/api/v1/imports` reads a Cardmarket order (PDF or pasted text), a card list, a CSV/TSV file or an OpenYuGi backup into a **draft**. The draft shows every line and what saving would do. Nothing else changes until you save it.

- **Kind:** the filename and the content say what it is. If that is wrong, send `kind` with the file (`cardmarket_order`, `card_list`, `csv`, `collection_backup`, `scan_export`); on the Import page it is the choice "Kind".
- **Every line is a row:** cards, sealed products, accessories (sleeves, dice), storages of a backup, and lines that could not be read (`unread`). Lines that are neither an article nor a known part of the document are in `ignored_lines`, unused CSV columns in `warnings`.
- **Status:** `new`, `adds_to_existing`, `changes`, `skipped`, `needs_decision`, `unread`, `saved`, each with a `reason`. A printing is only chosen if set, number, rarity and name do not contradict each other; otherwise the possible ones are offered. A similar rarity (`Rare` and `Ultra Rare`) is not the same rarity; `Ultra` is read as `Ultra Rare`, and `Common / Short Print` as whichever of the two is known. Rows about the same stack get one common result; if they give different prices for it, you are asked.
- **Rarities in doubt:** for codes on the catalog's list of doubts (`GET /updates/catalog/doubts`) a row without a stated rarity needs a decision. Rarities the catalog may lack are offered with `in_catalog: false`; texts that are no rarity ("New", "2") are never offered.
- **`notes`** say what was assumed or left open. Prices such as `1.000` and dates such as `03/11/2026` can be read in two ways and are left open, in the rows and in the head of the document. Shipping or fees that are printed but not clear are listed in `order.unclear` and must be entered. `1 000,00 EUR` in an article line is left open too, because the 1 can belong to the name.
- **Currencies:** each price keeps the currency printed with it (`currency` and `market_currency` of the row). If some prices name none while others name a foreign one, `order.unclear` contains `currency`: set `order.currency`, which counts for those without a sign. Prices are stored in euro, so every other currency needs a rate (`order.rates`, for example `{"USD": "0.92"}`). `saves.lost_prices` counts the prices that have none, and saving is refused until the rate is known or `options.without_prices` says that they stay empty. Without a rate of your own, each price uses the rate of the day of its row, then that of the order; a price without any day and a market price use today's. A recorded purchase has one day and one rate. `saves.rates` lists what is used, by currency and `basis` (`day`, `today`, `market`, `typed`), and each row has `unit_rate` and `market_rate`.
- **`prices_only`** sets prices and dates of copies that are there, in every storage unless the row names one, and only where they are empty (`overwrite_prices` changes that). With `record_purchase` the order becomes the purchase of these copies: no copy is added, and the price covers as many copies as were bought. A row whose copies have a recorded origin already needs a decision, so that nothing is paid for twice; a row with more copies than there are is recorded in full and says how many were found.
- **`replace`** with a backup brings back exactly the stacks in it: copies, prices, how many copies a price covers (`priced_copies`), dates, market prices, slots and scan times. A table or list changes only what it has a column for. `saves.prices` counts stacks whose values change while the number of copies stays.
- **`earlier`** names the latest other import of the same file and whether it is `saved`.
- **Price history:** saving an order writes what was paid per printing as a `purchase` point (source `cardmarket-purchase`, others `purchase`). Such points never enter market prices or the value of a collection, and the undo takes them back. Every line of every purchase is a point of its own, also on the same day. A damaged price history does not stop the import; the answer then has a warning.
- **Dates with a purchase:** a stack has one date for all of its copies. With `prices_only` an order therefore dates only stacks it paid for as a whole, or all of them if it was for all copies. The row says how many copies get a price and how many a date.
- **Empty fields with `replace`:** in a table an empty price or date means "not said", and what is there stays; the row says so. Only OpenYuGi's own backup says "none" with it.
- **`saves.new_prices`** counts the copies that get another purchase price with `prices_only`; **`saves.kept_storages`** the storages that `replace` leaves in place, empty, because the file does not name them.
- **Open rows as a file:** `GET /imports/{id}/open-rows`; a table keeps its headings and quotes and gets the line and the reason as two more columns. Corrected, it can be imported again.
- **`saves`** says exactly what saving does. `copies` counts cards and sealed products that are added. Accessories belong to the cost of the order, never to the collection. With `arrived: false`, copies are `expected`: neither owned nor part of any value.
- **Not received:** `missing`, `not_sent` and `cancelled` count single copies. `suggested_refund` is only shown; `refunded` is what you enter.
- **Order:** `adds_up` compares the articles, shipping and fees with the totals printed on the document.
- **Before saving:** an order can only be saved when every row is matched or left out (`block_reason`). `saves.left_out` counts the rows you left out, `GET .../rows?left_out=true` lists them. With `replace`, copies the file does not name are removed; a row you left out says how many of its copies that concerns, and `GET .../removals` names every stack that shrinks or goes, with copies and storage.
- **`revision`** protects against overwriting someone else's change; **`base`** changes when a stack, price, product or purchase that saving would touch has changed.
- **Saving:** `POST .../commit` with the `revision` and `base` you looked at. It saves exactly that, into collection, ledger and draft together, or nothing (409 with the reason). A repeated request does not save twice. Open rows stop it (`unresolved: stop`) or stay in the draft (`keep`) and can be saved later; the rows of an order, and of a list with `replace`, must all be decided first. What was saved is `saved` and cannot be edited.
- **Undo:** `POST /undo` with the `operation_id` takes back all of it, and the draft can be edited and saved again. If copies were sold, moved or edited since, it is refused as a whole.

Limits: 20 MB per file and 50,000 rows. A PDF is read in a process of its own with at most 200 pages, 5 million characters, 30 seconds and 512 MB of memory (on Windows there is no memory limit). Drafts and the unchanged source are kept in `data/imports/` until they are deleted; they can contain the address on an order. The history (`docs/History.md`) keeps the rows you corrected, with their source text and comment, also after the draft was deleted.
