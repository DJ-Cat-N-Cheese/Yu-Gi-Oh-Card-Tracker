# Import

**Add → Import** reads a file or pasted text. OpenYuGi finds out by itself what it is:

- a Cardmarket order (PDF or text),
- a table (CSV) from another program,
- a list with one card per line, for example `3 Azure Dragon`,
- a backup of a collection or a scan session.

![Import](images/import.jpg)

1. Choose the file, drop it, or paste text.
2. Choose the collection, and what to do: add the cards, take them away, only fill in prices, or replace everything.
3. Rows that are not certain wait for your answer. Nothing is guessed.
4. Press **Import**. Until then nothing in your collection has changed.

You can stop at any time and go on later; unfinished imports are on the same page. An import can be undone as a whole.

An order can also be recorded as a purchase, with postage and fees. Prices in another currency are converted at the rate of
their day, and the preview says which. You can enter another rate, see [Exchange rates](Updates.md#exchange-rates).

To put two collections together, use **Add → Merge**.

## Import drafts (API)
`/api/v1/imports` reads a Cardmarket order (PDF or pasted text), a card list, a CSV/TSV file or an OpenYuGi backup into a **draft**. The draft shows every line and what saving would do. Nothing else changes until you save it.

- **Kind:** the filename and the content say what it is. If that is wrong, send `kind` with the file (`cardmarket_order`, `shop_order`, `card_list`, `csv`, `collection_backup`, `scan_export`); on the Import page it is the choice "Kind".
- **A card list** has one card per line: `3x Test Dragon (TDE) [NM, 1st Edition, DE]`. Round brackets hold the set; in square brackets stand the condition, language, edition and rarity, in any order and in one pair or several. `1st Edition`, `1st Ed`, `First Edition`, `1. Auflage`, `Unlimited` and `Limited` are understood, and so are a table's edition and condition columns. What is not known is said in `notes` and nothing is taken from it; a printing that only exists as a Limited Edition is not taken as 1st Edition.
- **The list of the Cards page** (More → Export as CSV or JSON) has one line for each kind of copy with what Import needs to bring it back: what was paid (`purchase_price`, `priced_quantity`, `purchase_date`), `market_value`, `scanned_at`, the printing (`variant_id`, `image_id`) and the storage it lies in (`storage_type`, `storage_layout`, pages, rows, columns, dividers, description, set code, photo name). `price_today` is what the printing was worth that day and is never read as what was paid. An older list calls it `price`: a table with nearly all columns of that list has it left out, says so, and it can be chosen as the price paid. In any other table `price` is read as paid. A storage without any card, the name and description of the collection, and the photo files themselves are not in this list; **Everything, JSON** and the backup have them.
- **Every line is a row:** cards, sealed products, accessories (sleeves, dice), storages of a backup, and lines that could not be read (`unread`). Lines that are neither an article nor a known part of the document are in `ignored_lines`, unused CSV columns in `warnings`.
- **Status:** `new`, `adds_to_existing`, `changes`, `skipped`, `needs_decision`, `unread`, `saved`, each with a `reason`. A printing is only chosen if set, number, rarity and name do not contradict each other; otherwise the possible ones are offered. A similar rarity (`Rare` and `Ultra Rare`) is not the same rarity; `Ultra` is read as `Ultra Rare`, and `Common / Short Print` as whichever of the two is known. Rows about the same stack get one common result; if they give different prices for it, you are asked.
- **Rarities in doubt:** for codes on the catalog's list of doubts (`GET /updates/catalog/doubts`) a row without a stated rarity needs a decision. Rarities the catalog may lack are offered with `in_catalog: false`; texts that are no rarity ("New", "2") are never offered.
- **`notes`** say what was assumed or left open. Prices such as `1.000` and dates such as `03/11/2026` can be read in two ways and are left open, in the rows and in the head of the document. Shipping or fees that are printed but not clear are listed in `order.unclear` and must be entered. `1 000,00 EUR` in an article line is left open too, because the 1 can belong to the name.
- **Currencies:** each price keeps the currency printed with it (`currency` and `market_currency` of the row). If some prices name none while others name a foreign one, `order.unclear` contains `currency`: set `order.currency`, which counts for those without a sign. Prices are stored in euro, so every other currency needs a rate (`order.rates`, for example `{"USD": "0.92"}`). `saves.lost_prices` counts the prices that have none, and saving is refused until the rate is known or `options.without_prices` says that they stay empty. Without a rate of your own, each price uses the rate of the day of its row, then that of the order; a price without any day and a market price use today's. A recorded purchase has one day and one rate. `saves.rates` lists what is used, by currency and `basis` (`day`, `today`, `market`, `typed`), and each row has `unit_rate` and `market_rate`.
- **`prices_only`** sets prices and dates of copies that are there, in every storage unless the row names one, and only where they are empty (`overwrite_prices` changes that; of a purchase it replaces at most as many prices as the order names copies, `present.replaces`. If these can be in several places, or in several slots of one storage, the row lists them in `choose` and keeps the prices until its `place` names one or more of them. If one place has just as many copies as the order, it is taken, and `others` lists the rest). With `record_purchase` the order becomes the purchase of these copies: no copy is added, and the price covers as many copies as were bought. A row whose copies have a recorded origin already needs a decision, so that nothing is paid for twice; a row with more copies than there are is recorded in full and says how many were found.
- **Cards that are there already:** `present` counts how many cards of an order the collection has, and how many of them without a price; nothing is chosen by that. Per row, `found` and `places` say the same. `there` of a row says how many of its copies only get price and date; the others are added, whatever `mode` says for the rest of the order. Only so many copies get the price, also from a list without a purchase; a list row without `there` is the price of every copy. A price that covers only some copies (`priced_quantity`) counts once: first for those that are there.
- **`replace`** with a backup brings back exactly the stacks in it: copies, prices, how many copies a price covers (`priced_copies`), dates, market prices, slots and scan times. A table or list changes only what it has a column for. `saves.prices` counts stacks whose values change while the number of copies stays.
- **`earlier`** names the latest other import of the same file and whether it is `saved`.
- **Price history:** saving an order writes what was paid per printing as a `purchase` point (source `cardmarket-purchase`, others `purchase`). Such points never enter market prices or the value of a collection, and the undo takes them back. Every line of every purchase is a point of its own, also on the same day. A damaged price history does not stop the import; the answer then has a warning.
- **Dates with a purchase:** a stack has one date for all of its copies. With `prices_only` an order therefore dates only stacks it paid for as a whole, or all of them if it was for all copies. The row says how many copies get a price and how many a date.
- **Empty fields with `replace`:** in a table an empty price or date means "not said", and what is there stays; the row says so. Only OpenYuGi's own backup says "none" with it.
- **`saves.new_prices`** counts the copies that get another purchase price with `prices_only`; **`saves.kept_storages`** the storages that `replace` leaves in place, empty, because the file does not name them.
- **Open rows as a file:** `GET /imports/{id}/open-rows`; a table keeps its headings and quotes and gets the line and the reason as two more columns. Corrected, it can be imported again.
- **`saves`** says exactly what saving does. `copies` counts cards and sealed products that are added. Accessories belong to the cost of the order, never to the collection. With `arrived: false`, copies are `expected`: neither owned nor part of any value.
- **Not received:** `missing`, `not_sent` and `cancelled` count single copies. `suggested_refund` is only shown; `refunded` is what you enter. The page says "Missing" for all three. `money.not_received` is what is still to claim back: missing copies whose refund is not entered. Of a saved order the money is added later with `do: refund` and the `line`.
- **Order:** `adds_up` compares the articles, shipping and fees with the totals printed on the document.
- **What the seller changed:** `sent: changed` (the same card, but in German) or `sent: replaced` (something else instead) with the new values says that the row was read rightly and something else came. `was` keeps what had been ordered; with a `quantity` below that of the row, so many copies become a row of their own. Without `sent` the values are a correction of what was read. `POST /imports/{id}/rows` adds what came in addition (`added`), `DELETE /imports/{id}/rows/{row}` takes it away again. `order.amounts` holds tips, refunds and other amounts of the whole order, each with a day and a note. `money.ordered_total` is the order before all of this, `money.paid` what it cost in the end; `adds_up` is about what had been ordered. After saving, `POST /money/orders/change` goes on from there.
- **Before saving:** an order can only be saved when every row is matched or left out (`block_reason`). `saves.left_out` counts the rows you left out, `GET .../rows?left_out=true` lists them. With `replace`, copies the file does not name are removed; a row you left out says how many of its copies that concerns, and `GET .../removals` names every stack that shrinks or goes, with copies and storage.
- **`revision`** protects against overwriting someone else's change; **`base`** changes when a stack, price, product or purchase that saving would touch has changed.
- **Saving:** `POST .../commit` with the `revision` and `base` you looked at. It saves exactly that, into collection, ledger and draft together, or nothing (409 with the reason). A repeated request does not save twice. Open rows stop it (`unresolved: stop`) or stay in the draft (`keep`) and can be saved later; the rows of an order, and of a list with `replace`, must all be decided first. What was saved is `saved` and cannot be edited.
- **Undo:** `POST /undo` with the `operation_id` takes back all of it, and the draft can be edited and saved again. If copies were sold, moved or edited since, it is refused as a whole.

Limits: 20 MB per file and 50,000 rows. A PDF is read in a process of its own with at most 200 pages, 5 million characters, 30 seconds and 512 MB of memory (on Windows there is no memory limit). Drafts and their source are kept in `data/imports/` until they are deleted. Of an order only its text is kept, without the names and addresses below "Seller" and "Buyer" (also in German, French, Spanish and Italian); an address anywhere else in a document is not recognized. Drafts from before OpenYuGi left them out can still contain them. The history (`docs/History.md`) keeps the rows you corrected, with their source text and comment, also after the draft was deleted.

### Orders from Cardmarket
A Cardmarket order (the PDF of a purchase, or its text) is read by **fixed rules only**: the code in `src/services/cardmarket_parser.py`. No AI, no text recognition and no internet connection is involved, so the same document always gives the same lines. `tests/test_shop_orders.py` holds this. A line the rules do not know is shown as `unread`; it is never guessed.

- **Dates:** `order.moments` has when it was `ordered` ("Unpaid" on the document), `paid`, `sent` and `arrived`, with the time as printed, and the `tracking` code. "Not yet" and what is missing are `null`. The purchase itself is dated by the day of the payment.
- **On its way:** if the document says "Not yet arrived", `options.arrived` starts as `false`: the cards wait until the parcel is marked as arrived (**Arrived** at the order, or `POST /money/entries/{id}/arrived` with `collection`), and then go where the import was to put them. You can switch it before saving.
- **The same order again:** upload the document again after it was sent or arrived. The draft names the order that is there (`order.duplicate_of`) and what the document newly knows (`order.new_dates`). `POST /imports/{id}/dates` with the `revision` and `base` you looked at adds exactly that; cards and costs never come twice. One undo takes the dates away again. An order that was saved without its number is recognized by its day, seller, copies and prices, or by most of its lines; `order.duplicate_day` is then its day, and the number is among `order.new_dates`. If it is another order, `options.again` says so. The same goes for an order that was saved without its purchase, or whose purchase was deleted since: its cards may be there already, so they are only added a second time with `options.again: true` (and `record_purchase: false` while the order is still recorded), which nobody but the owner should decide.
- **An order that was deleted** is known again when its document is imported once more, also if its first import was thrown away: by its number, or without one by its day, seller and at least half of its lines. If its cards stayed and are still in a collection, wholly or partly, `order.known_again` says so (it is also in `warnings`), and the draft starts as `prices_only`, so no card comes twice; the collection is the one that has most of them, unless you name one. With `mode: add` it is saved only with `options.again: true`. If its cards were taken out with it, or none of them is in any collection any more, it is an ordinary new import. This is read from the ledger's journal and the saved operations (`deleted_orders.py`). If the printing id has changed, pricing the kept copies requires a single matching printing with the same card, set code, rarity and artwork. Condition, language, edition and any chosen storage must still match.
- **Deleting an imported order** asks whether its cards stay or go too. Only copies that this order brought, that are still there and not sold are taken out; one undo brings back the order and the cards. Sealed products of the order go or stay with the cards: kept ones are on the shelf at an unknown cost, those still on their way are not. Over the API that is `DELETE /purchases/{id}?remove_cards=true`, over MCP `ledger_remove` with `with_cards`.
- **Prices of an order that is deleted:** if its import gave prices to copies that were there before, `restore_prices=true` takes price and day back to what stood there, also after the prices were replaced. A price that was changed since stays, and `warnings` names it. Without it all of them stay; the answer counts them in `prices_kept`. When the order's copies leave an older stack that had no date, the day supplied by that order goes with them if the original stack remains and the date has not changed. The default `ledger_remove` tool leaves the collection alone, keeps sealed products on the shelf and says how many, and warns about prices that may stay after deleting an imported card purchase.

A document does not always say which printing you got. Then the line is asked, never taken:

- **Several artworks.** The catalog rarely knows which picture a printing shows, so a card with several is asked.
- **With or without letters.** Early sets exist as `LOB-005` and as `LOB-EN005`, at very different prices. Both are offered, also if the catalog lists only the one without letters; the other is then marked `in_catalog: false`.
- **Another number, name or rarity** than the catalog knows for this card.
- **Two versions in one document** (`V.3`, `V.4`) where the catalog knows one printing.
- **An ending in the set.** `DCR-25TH` is the reprint for the 25th anniversary; the codes with letters come first, but Europe's first edition had letters too, so it is asked. For `IOC-KR` and other endings of a region that the catalog does not list, the row offers the code of that region, marked `in_catalog: false`, and never a printing in another language.

`(V.2 - Common)` is Cardmarket's own count. In which order it counts is known nowhere, so it never decides; it stands beside the question. Each choice shows picture, code, rarity and `value`, the price of that very printing. Lines with the same question have `equal_rows` above 0: with `for_equal: true` one answer counts for all of them.

### Orders from other sites
Give the confirmation (a mail, a page, a PDF) to an assistant that is connected to OpenYuGi ([MCP](MCP.md)). It reads the confirmation and sends what it says with `import_order`, or `POST /api/v1/imports/orders`. The order lands in the same preview as a Cardmarket order, with the same matching and the same questions, under **Add → Import**. Nothing is saved until you save it there, or tell the assistant to (`import_save`). Whether the assistant may call that tool without asking you is a setting of the assistant; a `read` key can neither send nor save.

The shop in this example is invented:

```bash
curl -X POST "$OPENYUGI/api/v1/imports/orders" -H "Authorization: Bearer $OPENYUGI_API_KEY" -H "Content-Type: application/json" -d '{
  "order": {
    "site": "Kartenturm Beispielshop", "reference": "KT-1001", "currency": "EUR",
    "moments": {"ordered": "2026-11-03T14:02", "paid": "2026-11-03", "sent": "2026-11-05", "tracking": "LX000000000DE"},
    "shipping": "4.90", "total": "60.90",
    "lines": [
      {"name": "Test Dragon", "code": "TDE-EN001", "rarity": "Ultra Rare", "language": "EN", "condition": "NM", "first_edition": true, "quantity": 2, "price": "3.00"},
      {"kind": "sealed", "name": "Test Defenders Booster Box", "code": "TDE", "language": "EN", "price": "50.00"}
    ]
  },
  "options": {"arrived": false}
}'
```

- `price` is that of one copy. What the confirmation does not name is left out and stays unknown; without `shipping` the person is asked. `seller` is for market places. There is no field for an address, and unknown fields are refused.
- **Sent twice, one order:** the same order again answers with the draft that waits (`replayed`). Once it is saved, a later message about it can only add dates, as above. `reference` makes this certain.
- Cardmarket is refused here: send its PDF or text to `POST /imports`.
