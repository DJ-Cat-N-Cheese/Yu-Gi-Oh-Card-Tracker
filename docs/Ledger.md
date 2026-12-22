# Ledger, sealed products and openings

A hobby overview of what cards and sealed products cost and brought in. It is not a tax record.

## Records

`data/ledger/journal.jsonl` holds one operation per line, with the complete new value of every record it changed. Lines are only ever added; the current state is the journal read from top to bottom. Undo adds an operation that puts the previous values back; undoing that undo brings the change back. Every operation is also written to the [history](History.md).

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

There is one undo for all of it, however it is started: `POST /undo`, `POST /ledger/undo` or the undo of the collection page. `data/operations/log.jsonl` keeps what was done, with the changed stacks. An older change can be undone only while no later one touched the same stacks; the answer names the one to undo first (`undo_first`). Otherwise the later one could never be undone.

Collection files are locked between OpenYuGi processes too. Whoever finds one busy waits three seconds at most, then gets "try again in a moment" (API: `503`); reading never waits. On a drive that refuses locks, or in a read-only folder, collections are saved and backups made without this protection, and the log says so once. An older OpenYuGi running on the same data does not know the locks. If another program that knows no locks writes the collection file while an operation is being saved, the operation is refused.

### Transactions

| Transaction | Meaning |
| --- | --- |
| `buy` | Copies and what they cost, plus shipping, fees, discounts |
| `sell` | Copies and what they brought in, minus fees and postage |
| `open` | One sealed copy is opened; its cards are `pull` records |
| `expense` | Sleeves, grading, ... |
| `adjust` | Copies in (`opening_balance`, `found`), copies out (`missing`, `not_sent`, `cancelled`, `lost`, `damaged`, `given_away`, with the money refunded for them), or only money back (`refund`) |

A **lot** is the copies of one purchase line, or one card pulled from a product. Costs belong to lots. An item is an `item_ref` (`kind`, `game`, `key`, plus facets such as language and condition); the ledger itself knows no game rules.

## Cost rules

- Amounts are whole cents. Dividing uses largest remainders, ties to the earlier part, so parts always add up to the whole.
- Amounts are entered as plain decimal text: `"1234.50"`. `"1.000"` and `"1,50"` could mean two things and are refused with an explanation; importers convert their own format first.
- Shipping, fees and discounts are spread over the lines by line amount. As long as one line has no price they cannot be spread: they stay with the order, and the priced lines keep their own price (provisional). In the balance, shipping and fees that wait are part of `acquired` (`not_spread`); a discount that waits is shown apart (`discounts_waiting`). A discount always lowers the amount and a fee always costs, whatever sign is sent.
- A missing price or exchange rate means **unknown** cost, never zero. Foreign amounts use the rate stored with the transaction; the converted total is rounded once, half up.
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
- **Packs taken out unopened** become loose packs in stock with one pack's share each, while running or later. While the opening runs their cost is provisional too, and so is the result of a sale. Finishing early asks what became of the other packs: `keep_sealed`, `sold` and `given_away` take them out, `not_scanned` leaves their share with the opening.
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
| The scan was taken out of a product before | `choose`, nothing preselected |
| None fits | `none`: an ordinary card. Ordered copies and products still marked as sealed that could contain it are named |

Ordered copies count as expected if the purchase line says so (`expected`) until they are confirmed (`POST /ledger/transactions/{id}/receive`, or a scan with `order_lot_id`). Copies received or counted long ago play no role: the scanned card is another physical card. The choice "I am scanning into this one" (`/openings/scan-target`) is kept for all devices until it is cleared, the product is finished, or no card came for 12 hours. The same printing twice in one pack is recorded with a hint (`same_in_pack`), because it is often one card scanned twice.

Cards already in a collection are never claimed: only a scan that is handed in with its own `source_ref` can be assigned, once. Assigning does not add the card to a collection. The next card goes to the highest started pack until it is full, then to the next pack, and to gaps in earlier packs last. Every assignment can be moved, released or corrected, one or many at once, also after the product is finished; counts and costs follow. If a released card was already sold, that sale's cost becomes unknown.

## API

Request and response types are in `/api/docs`. Amounts are strings such as `"12.34"`, `null` is unknown. Errors carry `detail.code` and `detail.message`. Send an `Idempotency-Key` header with writes: repeating the same request returns the first answer with `"replayed": true`; the same key for something else gives `409`.

What happens to opened products arrives on the live channel (`docs/API.md`), topic `openings`, as an `OpeningEventOut`: `opening.changed`, `cards.unassigned` (scans that need a decision) and `scan_target.changed`. `GET /openings/events/latest` shows the last saved one.
