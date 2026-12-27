# Ledger, sealed products and openings

A hobby overview of what cards and sealed products cost and brought in. It is not a tax record.

## On the pages

- **Cards → Sealed** lists displays, packs and decks: closed, being opened, opened and sold. **Add product** adds one with what
  it cost. Open it, and scan its cards pack by pack; the page shows what the cards are worth against what you paid.
- **Money → Purchases** has every order, sale and expense. **Import order** reads one from Cardmarket and brings its cards
  along; **Add entry** is for everything else. A sale can take the cards out of the collection in the same step.
- **Money → Profit and loss** adds it up by month, card, product or opening. What is not known is named, never counted as 0.
  If you never wrote down what you paid, **Add opening amount** spreads one sum over the cards.
- **Another currency** is converted at the rate of that day, by itself. You can enter your own rate for one order, or for a day
  under **System → Updates → Exchange rates**.
- If the file is damaged or an entry is missing, these pages say so. **Look at it** shows what is wrong and helps to repair it.

The rest of this page is for programs and developers.

## Records

`data/ledger/journal.jsonl` holds one operation per line, with the complete new value of every record it changed. Lines are only ever added; the current state is the journal read from top to bottom. Undo adds an operation that puts the previous values back; undoing that undo brings the change back. Every operation is also written to the [history](History.md).

Besides transactions, products and openings, the ledger holds `order_times` (when an order was ordered, paid, sent and arrived, under the id of the order; the day of the entry and the day it arrived count if somebody corrected them) and `seller` (names that a person joined or kept apart).

Several processes may use one ledger. A writer locks `journal.jsonl.lock` from reading the latest state until its line is on disk; if the lock stays busy for 15 seconds, nothing is written and the request fails with an error.

### The file, and what happens if it is damaged

Lines are numbered without gaps (`seq`), and each ends with a checksum (`sum`: the first 32 hex digits of SHA-256 over the previous line's `sum` and this line without its own). Changed, removed, added and moved lines are therefore noticed; a line that merely looks like a newer format (one changed byte) counts as damaged, because its checksum does not fit. An operation is written and flushed to disk completely or not at all; an unfinished last line (a crash while writing) is set aside in `journal.jsonl.unfinished`.

- **Damaged line:** figures after it could not be trusted, so reading and writing stop with `503 ledger_damaged`. `?allow_incomplete=true` on a `GET` answers with what comes before that line; the header `X-Ledger-Incomplete` says so.
- **Written by a newer version** (`503 ledger_newer`): the data is fine; update the app.
- **Repair:** `python -m src.cli ledger check`, then `ledger repair`, or `GET /api/v1/ledger/repair` (admin). Damaged and missing lines are rebuilt from the history, and their checksum proves that they are exactly what was written. The history can know several continuations, for example after a backup was tried out. One is taken only if the file confirms it: the next readable line, or the checksum a damaged line still carries, has to follow from it. Otherwise the place counts as `lost`, with the possible entries as `candidates`; the owner can pick one (`choose=<number>:<operation id>`, `--choose`). The proposal is only shown. It is saved with `--yes` (or `POST` with the `token` of the proposal), and the damaged file is kept as `journal.jsonl.damaged-<time>`. Entries the history does not have are listed as `lost` or `unproven`, and a readable entry that cannot stay as `removed`; all three need an explicit yes (`--accept-lost`). `--cut` keeps only what comes before the damage. A saved repair tells the history the new checksums, so the next damage can be repaired as well.
- **Missing entries:** lines cut off at the very end, an older copy put back or a deleted file leave no trace in the file. At the first question and before the first write, the ledger is compared with the history. Saved entries that are not in the file are listed in `GET /ledger/status` (`state: missing_entries`) and by `ledger check`, also after new entries were added, until the owner brings them back (`repair` with `include_later`; they are added at the end, and not if the same record was changed since) or agrees to be without them (`POST /ledger/missing/accept`, `ledger repair --accept-missing --yes`), as after restoring a backup on purpose.

### Changes that also touch the collection

Saving an import changes the collection and the ledger. `src/services/operations.py` makes sure that both happen or neither: the new collection file is prepared, a note with the whole change goes to `data/operations/`, the ledger entry is written, and only then the collection file takes its place. The ledger entry decides. After a crash or a full disk, the next start (and every following change) finds the note and finishes the change if the ledger has the entry; otherwise it throws the note away.

A part that can never follow, for example a damaged import draft, is left out and named in `warnings`; it does not hold up anything. A damaged note waits for the owner like the case below, without blocking other changes.

If something else changed the same stacks in between, nothing is overwritten. The operation waits in `GET /operations/pending` with its `problem`, and `POST /operations/{id}/resolve` decides: `keep` the collection as it is, or `take_back` the ledger entry and every stack that still is as the operation left it.

There is one undo for all of it, however it is started: `POST /undo`, `POST /ledger/undo` or the undo of the collection page. `data/operations/log.jsonl` keeps what was done, with the changed stacks. An older change can be undone only while no later one touched the same stacks or the same scan; the answer names the one to undo first (`undo_first`). A collection renamed since is found; if one of the collections is gone or cannot be read, nothing is undone and the answer names it. Otherwise the later one could never be undone.

Collection files are locked between OpenYuGi processes too. Whoever finds one busy waits three seconds at most, then gets "try again in a moment" (API: `503`); reading never waits. On a drive that refuses locks, or in a read-only folder, collections are saved and backups made without this protection, and the log says so once. An older OpenYuGi running on the same data does not know the locks. If another program that knows no locks writes the collection file while an operation is being saved, the operation is refused.

### Sales take the copies out of the collection

`POST /ledger/transactions` accepts `apply_to {collection, entries}` for sales and for copies that were lost, damaged or given away. The named stacks shrink in the same operation, and one undo brings copies and money back. Without `entries` the stack is chosen only if there is one choice; otherwise `409` lists them. Copies of the entry that are not taken from a stack are named in `warnings`. Removing or correcting only the entry later leaves the collection as it is, and says so.

### An order that was changed

A seller writes: I do not have this one, that one is German, here is something else instead. `src/services/order_changes.py` changes the order, the cards and the money together:

* **Not sent**: the copies stay on their line and leave through an adjustment `not_sent` with its own day and the money that came back.
* **Changed or replaced**: the line has the new item and keeps its price unless another one is given. If only some copies are meant, they become a line of their own. What had been ordered, the day and the note are kept in a record `order_changes` next to the order.
* **Added**: a new line. Without a price the total stays what was paid.
* **Tip and other amounts** of the whole order are other costs with a day and a note, shared like postage. **A refund** is an adjustment `refund` on its own day, for one line or shared among all by what they cost.

If some copies never came (`missing`, `not_sent` or `cancelled`), each missing copy keeps its original price. A refund for missing copies that exceeds their price pays back postage first, up to the postage still available. Spread the rest of the postage among the copies kept, including those already sold, opened or still on the way. Use their prices as weights, or equal shares if all are free. If nothing came, the order keeps any unrecovered postage as a loss.

A credit for a named line reduces the costs of all its copies proportionally. An order-wide credit reduces the costs of the copies kept first, then the missing copies. No cost goes below zero. For example, with 6.40 of goods received, 2.10 missing, 1.25 postage, 2.10 returned for the missing goods and a separate 1.00 order credit, the received goods cost 6.65. The missing goods cost 2.10 and their refund covers that exactly.

The book recalculates those costs from the journal, including earlier sale results and the costs of cards from opened products. Sales and openings take copies from the front of a line. Each report of missing copies takes them from the back in recording order. Conversion still rounds the transaction total once. Without an active non-delivery report the original line-first rounding applies.

New refund lines record the purchase ID in `link.refund_order` and `line` or `order` in `link.refund_scope`. Earlier versions sometimes wrote identical entries for a shared refund and several item credits. If their scope is unclear, the entire order keeps its earlier allocation. Profit and loss and the order-change preview identify the order and explain why. Unknown prices and unconverted costs stay unknown.

On Purchases and sales, the date filter counts money back on the day of the refund. An order still shows every refund in its details, including those outside the selected dates.

The total before the first change stays readable (`original_total`). For the seller, copies that were not sent or were replaced count as not received. The order number stays, so the same document read again finds the order and brings nothing back.

The same can be said before an order is saved, in the preview of its import (see [Import](ImportTools.md)); it leads to the same records.

Nothing is guessed: a copy is only taken from a stack where the history proves that it lies there. Otherwise the preview asks.

### Old storages of the type "Sealed Product"

`GET /sealed/old-storages` lists them with a product each could become; nothing changes by looking. `POST /sealed/old-storages/convert` takes the owner's answer (product, number of copies, price if known) and makes product, stock and storage change together, with one undo. An empty storage goes away; one with cards in it stays as a box. Its description becomes the note of the entry. Two storages of one name are refused. A missing price means unknown cost, not free. `POST /sealed/old-storages/keep` says that it is no sealed product: it becomes a box and is not listed any more.

### Transactions

| Transaction | Meaning |
| --- | --- |
| `buy` | Copies and what they cost, plus shipping, fees, discounts |
| `sell` | Copies and what they brought in, minus fees and postage |
| `open` | One sealed copy is opened; its cards are `pull` records |
| `expense` | Sleeves, grading, ... |
| `adjust` | Copies in (`opening_balance`, `found`), copies out (`missing`, `not_sent`, `cancelled`, `lost`, `damaged`, `given_away`, with the money refunded for them), or only money back (`refund`) |

A **lot** is the copies of one purchase line, or one card pulled from a product. Costs belong to lots. An item is an `item_ref` (`kind`, `game`, `key`, plus facets such as language and condition); the ledger itself knows no game rules. Requests need only `kind` and `key` (`<card_id>/<variant_id>`, or the product id): game, name and details are filled in from the card database, your collections and earlier entries. A product or printing nobody knows is refused; a new printing can be described with `info: {set_code, rarity}`. If exactly one known printing fits that description, it is used; if several fit, the answer names them. `kind: accessory` (sleeves, boxes) is known by its name and counts neither as card nor as sealed product. A collection file and a purchase can name the same printing by different ids. They count as one if card, set code, rarity and artwork are the same (`printing_key` in `src/services/printing_ids.py`); what is stored stays as it is. Copies whose artwork nobody can say stay a printing of their own, and `notes` of the results says how many.

## Cost rules

- Amounts are whole cents. Dividing uses largest remainders, ties to the earlier part, so parts always add up to the whole.
- Amounts are entered as plain decimal text: `"1234.50"`. `"1.000"` and `"1,50"` could mean two things and are refused with an explanation; importers convert their own format first.
- Shipping, fees and discounts are spread over the lines by line amount. As long as one line has no price they cannot be spread: they stay with the order, and the priced lines keep their own price (provisional). In the balance, shipping and fees that wait are part of `acquired` (`not_spread`); a discount that waits is shown apart (`discounts_waiting`). A discount always lowers the amount and a fee always costs, whatever sign is sent.
- A missing price or exchange rate means **unknown** cost, never zero. Without `fx_rate` a transaction gets the rate of its day (see [Updates.md](Updates.md#exchange-rates)); `fx_source` says where it is from (`ecb`, `hand`, `typed`) and `fx_day` from which day. Foreign amounts use the rate stored with the transaction; the converted total is rounded once, half up.
- Sales take the oldest matching copies (same printing, no contradicting condition, language or edition, not bought after the sale). The lots can be chosen per sale. Sold copies without a purchase record have unknown cost and stay out of profit.
- Missing, not sent and cancelled copies come from the order that is still on its way, and the answer names it. If several orders are waiting, the one meant has to be named. Only if nothing is on its way, the oldest matching copies are taken.
- **An opened product** first shares its cost between its **fixed contents** (promos included) and its **packs**: by value on the opening day if every fixed card and the loose pack have a price, otherwise by number of cards. Then each part is divided on its own. The answer names the rule used (`split_rule`: `value`, `cards`, `fullest_pack`, `unknown`, `none`). The price of a loose pack is looked up as soon as there is a promo, also one recorded by hand.

  Example: a tin for 20.00 with one promo and 3 packs of 9 cards.
  | Known prices | Promo | Each pack |
  | --- | --- | --- |
  | Promo 20.00, loose pack 4.00 | 20 / (20 + 12) = 12.50 | 2.50 |
  | Promo 20.00, no price for the pack | 1 of 28 cards = 0.71 | 6.43 |
- **Unknown pack size:** no size is made up. It is taken from the product if it is known there by now. Otherwise every pack counts like the fullest one recorded (`fullest_pack`). While no pack is recorded, the cost cannot be shared between promos and packs (`unknown`): the total stays right (`not_shared`), and cards and packs show an unknown cost. Finishing asks for `cards_per_pack`, or finishes that way with `accept_unknown_split`.
- **Still running:** recorded cards carry `recorded / expected cards` of their part, the rest stays with what is not opened yet. Provisional. If the pack size is unknown, packs started / packs is used.
- **Finished:** packs nobody recorded keep `their number / all packs` of the packs' part. The rest is spread over the recorded and the missing cards of the other packs by value on the opening day (or equally, if chosen). A card without a price that day counts with the median value of the priced cards of that opening (of two middle values the lower one) and is marked `estimated`. Without any price all cards count the same. If nobody knows how many cards are missing, their number and cost are shown as unknown and the recorded cards carry it all; the app asks for the number.
- **Packs taken out unopened** become loose packs in stock with one pack's share each, while running or later. While the opening runs their cost is provisional too, and so is the result of a sale. Finishing early asks what became of the other packs, with a number for each answer (`packs`, together all of them): `kept`, `sold`, `given_away` and `lost` take them out, `not_scanned` leaves their share with the opening. `packs_left` gives one answer for all of them. `packs.closed_worth` of a running opening is what its closed packs are worth today, by the rule under "Profit and loss"; its `amount` is null if nobody knows.
- A card without a price gets it as soon as one is known, while the opening runs. A finished opening is settled again only on request.
- A refund belongs to what was bought. It is refused for a card or pack that came out of a product, whose cost is only a share: record it on the product.
- Values of the opening day are frozen with their sources, range, confidence and rule version. Later price changes do not move them. Moving a card to another product, changing the opening day or correcting the printing looks the value up again, unless the owner entered it.
- Any change that would not add up (selling a copy twice, removing a purchase whose copies are sold) is refused before anything is written. `GET /api/v1/ledger/balance` shows where every known cent is.

## Sealed products

A product has a type, set codes, packs per box, cards per pack, cards every copy contains (`fixed_cards` as a list or `fixed_count`), or for a case the boxes inside. Values come from the catalog, from the owner (asked once) or from the type itself (a booster pack is one pack); `origin` says which. Nothing is assumed silently: opening a product with missing values is refused with the list of what to enter, unless `allow_unknown` is set. Stock and state (sealed, opening, opened, sold) are read from the ledger. Ordered copies on their way (`expected`) are listed apart: they do not count as owned, are not in the stock's cost, and cannot be opened, sold, lost or given away before they are confirmed as received. `missing`, `not_sent` and `cancelled` take copies on their way first; those are then no longer expected.

## Which product does a scanned card belong to?

A running opening fits if it contains the card's set (or lists the card), has the card's language and has room left.

| Situation | Decision |
| --- | --- |
| The owner said which one they are scanning into, and it fits | `auto` for that one |
| The same, but the card does not fit there (full, finished, another set or language) | `choose`, with the reason; never silently another product |
| Exactly one fitting product has a pack in progress | `auto` |
| Neither, and a copy of the same printing is still expected from an order | `choose`; the likelier answer is preselected |
| One opening fits | `auto`: recorded, and visible with its reasons |
| Several fit | `choose`: the one used last is suggested |
| The language is unclear | `choose` |
| The card fits no open product, but was ticked off in one | asked about on the scan page: discard it, or it is one more copy |
| The scan was taken out of a product before | `choose`, nothing preselected |
| None fits | `none`: an ordinary card. Ordered copies and products still marked as sealed that could contain it are named |

Ordered copies count as expected if the purchase line says so (`expected`) until they are confirmed (`POST /ledger/transactions/{id}/receive`, or a scan with `order_lot_id`). Copies received or counted long ago play no role: the scanned card is another physical card. The choice "I am scanning into this one" (`/openings/scan-target`) is kept for all devices until it is cleared, the product is finished, or no card came for 12 hours. The same printing twice in one pack is recorded with a hint (`same_in_pack`), because it is often one card scanned twice.

### Scanning while a product is open

`POST /openings/cards/scan` saves each recognised card at once: one operation adds the copy to the collection and assigns it to product and pack, with its own undo. Nothing is collected for a later commit.

- **Once per scan:** the same `source_ref` never records twice, whatever the second request says, after a crash or from another device. After an undo, or after the card was taken out, the scan is asked about.
- **Not clear, not saved:** only `auto`, a named product or order, or the owner's `ordinary` is saved. Otherwise the answer is `saved: false` with the suggestion. A copy whose language or edition is unknown is refused.
- **Not identified yet:** `POST /openings/cards/hold` keeps the place in the pack, so that the next cards go to the right one. It is no copy and has no cost, but counts as `undecided`, and the opening cannot be finished unnoticed. Scanning the same `source_ref` again puts the card there; `POST /openings/cards/drop` frees the place.
- **Corrections:** `PATCH /openings/cards/{pull_id}` changes the printing in collection and product together. Condition, language, edition and storage of the copy stay unless `card` names another one; the set code gets the letters of that language (`DS11-EN012` for a German copy is `DS11-DE012`). For a code without letters, which only English cards have, a copy in another language is refused (422) until `card.language` says it. `POST /openings/cards/take-out` removes a card that was scanned twice from both, in any order. Only the scanned copy is touched: at the place where it was saved, or where the history shows it was moved. What a correction does not name (condition, language, edition) stays as the copy is now, also if it was changed on its card page since. If it was sold or is not there any more, only the product changes and `warnings` says so. Moving and releasing change only the product; the card stays in the collection.

- **Cards nobody has to scan:** `POST /openings/{id}/contents` ticks cards off the list of fixed contents. With `into` (`collection`, and once for all: `storage`, `condition`, `language`, `first_edition`) the copies also go into that collection, as one operation with one undo; without it they are only recorded in the opening. Cards that were scanned or ticked off before are not added again: 409 `state_changed` if none is left. A ticked copy is corrected and taken out like a scanned one. A later scan of the same printing is asked about, because it is most likely that copy.

Only the opened products a change touches are calculated again, so scanning a display does not get slower with a long history.

Cards already in a collection are never claimed: only a scan that is handed in with its own `source_ref` can be assigned, once. `POST /openings/assign` alone does not add the card to a collection. The next card goes to the highest started pack until it is full, then to the next pack, and to gaps in earlier packs last. Every assignment can be moved, released or corrected, one or many at once, also after the product is finished; counts and costs follow. If a released card was already sold, that sale's cost becomes unknown.

## Profit and loss

`GET /ledger/results` adds up what was paid, sold, opened, lost and what is still held, as one total and by `area`, `item`, `product`, `opening`, `set` or `month`. Every grouping adds up to the same totals.

- **Unknown is never 0.** An amount of which nothing is known is `null`. If a part is unknown, the amount holds the known part and `unknown` counts the copies that are missing in it; show both together.
- Shipping and fees (`of_which_shipping_fees`, `sale_fees`) and discounts (`purchase_discounts`, `sale_discounts`) are separate figures, also while they wait for a price. `money_out` and `money_in` are after both.
- `result` = `realized` + `lost_result` + `unrealized` - `expenses` - `not_recorded_cost`. It is given without a period only: with `from` and `to` there is no value of that day.
- Opening moves cost, it is no profit or loss. Closed packs are valued by the price of a loose pack, otherwise by their share of the box price (`estimated`). That also goes for packs that were taken out or kept when finishing.
- **What a copy is worth today** is the price that the start page and the collection show for its printing, added up the same way: a cheapest offer counts and is marked `low`, a price known only for the card in general does not count. The printing is the one of the catalog, also if the copy was saved without its picture number and so has another id. A closed product has the price of its Cardmarket number, else one recorded under its name in the last 30 days. If neither has one, the last price entered by hand counts today, however old it is. If it names the product's id (`subject.product`, as the app does), it stays when the product is renamed; a price under a name belongs to that name. For an earlier day, such as the day of an opening, the prices collected on that day are used (rule `combined-…`), and the older price history (rule `history-1`) only if collecting began later.
- Copies in a collection that the ledger does not know count as held with unknown cost. All collection files count, so the same cards in two files count twice.
- `POST /ledger/opening-amount` spreads one amount ("about 800 for everything I had") over those copies by today's value; `preview` shows the rows, `token` saves exactly them. The amount is in EUR: an entry without any price that named another currency becomes one in EUR. An entry with other prices in a foreign currency is left out, with the reason.
- `collection` (repeatable; in `POST /ledger/opening-amount`: `collections`) chooses whose cards count as held; default: all. With a choice, cards that lie only in other files, or in none, are neither held nor "not in collection", and are left out of the opening amount with the reason. The figures of all files add up to the whole if no file repeats another. Which file holds the copy with which cost is taken from the scan, the import or the order that put it there. Where that is not recorded, or where copies of the same printing were taken out of that file by hand since, the purchases are shared out in the order of their dates and of the file names; if another split would give other costs, `notes` says for how many cards. Money and sealed products belong to no file and are always counted. `held_only=true` leaves out everything but the cards held in the chosen files, with their cost, value and result. If two of the files hold the same stacks, `overlaps` and `notes` say so, because their cards may be counted twice.
- `GET /ledger/items/{ref}` answers "What you paid" for `card:<id>`, `card:<id>/<variant>` or `sealed:<id>`: totals, average cost, purchases, sales and openings.

## API

Request and response types are in `/api/docs`. Amounts are strings such as `"12.34"`, `null` is unknown. Errors carry `detail.code` and `detail.message`, a sentence for people. `409` `state_changed`: something was changed meanwhile, for example the opening is already finished, so the same request cannot succeed any more; look again instead of repeating it. Send an `Idempotency-Key` header with writes: repeating the same request returns the first answer with `"replayed": true`; the same key for something else gives `409`.

If a sale loses its reply, the editor keeps the purchase choices shown when Save was pressed. An item opened afterwards loads its own purchases. Use “Try again” to repeat the original request once without booking a second sale.

What happens to opened products arrives on the live channel (`docs/API.md`), topic `openings`, as an `OpeningEventOut`: `opening.changed`, `cards.unassigned` (scans that need a decision) and `scan_target.changed`. `GET /openings/events/latest` shows the last saved one.

## Orders from before the ledger

Older versions kept orders in `data/purchases/purchases.json`. They are still shown under `/purchases`, but do not count in the results until they are moved; the results say so in `notes`.

- `GET /ledger/old-orders` is the dry run. It lists what would happen to each order, the unclear ones once more in `unclear`, the totals before and after per currency, products that would be created, and cards of which the ledger would then have more copies than the collections (`not_in_collection`: sold, given away or entered twice). A purchase the ledger already has counts once in the totals, in its own currency. If a collection file cannot be read, the dry run stops with the reason (409).
- `POST /ledger/old-orders/move` with the `token` of the dry run moves them in one operation with one undo (`POST /undo`). If anything shown there changed in between (orders, products, copies in the collections), it answers 409.
- Nothing is made up: an order without a date or items stays a note without copies; a price of 0 is unknown unless the order's total shows that the item was free; an order in another currency has no cost in EUR until you enter the rate; an order whose total differs from its items keeps its items.
- An order number that the ledger already has is not entered again: note, received date, attachments and the links to the collection are added to that purchase, and a different date or different articles are named. For the platform `other` the seller has to be the same too. Moving twice adds nothing.
- A sale recorded before the move keeps its unknown cost until it is saved again; `reasons` names it.
- The old file stays as it is, with a copy next to it (`purchases-before-ledger-….json`). If you undo the move, the orders are shown from the file again. Undo is refused while copies of these orders were sold or opened; undo that first.
- Prices that are written only on stacks of a collection, without an order, are not moved. For those there is the opening amount.
