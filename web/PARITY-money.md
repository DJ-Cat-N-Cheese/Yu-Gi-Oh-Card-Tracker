# What the older money pages do and where it is now

Before building: every line says where it goes. "Route" names what exists; "new" is missing on the server and built with the page. Status: open, page (built and tested in the browser).

Addresses: `/money` profit and loss, `/money/purchases` purchases and sales, `/money/purchases/:id` one entry, `/money/check` missing and damaged entries.

## Purchases (`src/ui/purchases.py`)
| Older function | New place | Route | Status |
|---|---|---|---|
| List of the orders, newest first | Purchases and sales: one list with sales, expenses and losses; older ones on request | new `GET /money/entries`: also orders that are only a note, which `/ledger/transactions` cannot show | open |
| Filter by platform | chip Platform; in the address | the same | open |
| Search seller, order, card | search field; also note and set code | the same | open |
| From, to | chip Date | the same | open |
| Number of orders | under the title | the same, summed by the server | open |
| Spent per currency, items and orders | under the title, one figure per currency, never added up; "Order in another currency" lists them | the same | open |
| Totals follow the search too | the same figures follow every filter | the same | open |
| Date, platform, seller, order number, number of items, total | row; order number when it is open | the same | open |
| "No date" | row says "No date, cost not counted" | the same | open |
| "import undone" | mark on the row, and what it means when it is open | the same | open |
| Open an order: item, printing, condition, language, edition, quantity, unit price, line total, collection | row opens in its place; the same on its own page | the same | open |
| Items, shipping, fees, total | below the lines; each line also with its share of postage and fees | the same | open |
| Received on | below the lines; Edit | `PUT /purchases/{id}` keeps it | open |
| Notes | below the lines; Edit | the same | open |
| Attachments (kept with an order, the page never opened them) | PDF opens the file | new `GET /money/entries/{id}/attachments/{name}` | open |
| Import a Cardmarket order | Import order | `/add/import` | open |
| Opened from the purchase history of a card: one order, "Show all orders" | `/money/purchases/:id` with a way back to the list | `GET /money/entries/{id}` | open |
| Delete: keep the cards | question with two choices; says how many copies stay | `DELETE /purchases/{id}` | open |
| Delete: remove the cards too, only if the order added some | second choice; greyed out with the reason if it added none | the same | open |
| Copies already sold or gone: warnings | in the question, and what could not be removed in the message | the same | open |
| Order whose import was undone: only the note goes | said in the question | the same | open |
| Result of deleting, number of cards removed | message with Undo | `POST /undo` | open |
| "No purchases match" and the hint to import | no match: Clear filters; nothing yet: Import order, Add entry | | open |
| Loading failed | message with Try again | | open |

## The rest of the old order (`/purchases`, `purchases_service`)
| Older function | New place | Route | Status |
|---|---|---|---|
| Enter an order (only by program) | Add entry, Bought | `POST /ledger/transactions` | open |
| Change an order (only by program) | Edit | `PUT /ledger/transactions/{id}` with its revision | open |
| Order number recorded twice is refused | message with a link to the entry that is there, and "Save it anyway" | `409`, `existing_id`, `allow_duplicate` | open |
| Moving the old list into the ledger, once | question on Purchases; opens what would happen to each order | `GET /ledger/old-orders`, `POST …/move` | open |
| Its totals before and after, per currency | in that window | the same | open |
| Its unclear orders with reasons | first in that window, each with its reason; what stays unclear can be opened and changed after moving | the same | open |
| Copies the collections do not have; new products it creates | in that window | the same | open |

## Ledger without a page so far (`src/cli.py ledger`, `/ledger`)
| Function | New place | Route | Status |
|---|---|---|---|
| Sales, with the copy that was sold and its cost | Add entry, Sold; "Which copy?" | `/ledger/transactions`, `/ledger/lots` | open |
| Take the sold card out of the collection | tick in the same form; asks which stack if there are several | `apply_to`, `409` names the stacks | open |
| Expenses | Add entry, Expense | the same | open |
| Not received, lost, damaged, given away, money back | menu of an entry | `type=adjust` | open |
| Ordered copies arrive | "Arrived" on the entry and per line | `POST …/receive` | open |
| Another currency and its rate | field in the form, entry shows paid, rate, euro | `fx_rate` | open |
| Opening amount for copies without a cost, with preview | button in the note on Profit and loss | `/ledger/opening-amount` | open |
| Profit and loss: in all, by month, product, single opening, set, card, collection | Profit and loss | `/ledger/results` | open |
| Collections that hold the same stacks: counted twice | note next to the figures | `overlaps` | open |
| Take back a change | message, History, Ctrl+Z | `POST /undo` | open |
| `ledger check` | banner on both pages if something is wrong; Check | `GET /ledger/status`, `/ledger/balance` | open |
| `ledger repair`: preview, choose between several entries, only up to the damaged line, take back later entries, accept what is lost | Check, administrators only | `GET, POST /ledger/repair` | open |
| `--accept-missing` | Check: "Leave them out" | `POST /ledger/missing/accept` | open |
| Damaged file is kept beside the ledger | said before repairing | the same | open |
| Copy of everything | link to Backup in Settings | `/settings` | open |
| Written by a newer version | banner: update the app, nothing is wrong with the data | `503 ledger_newer` | open |
| An interrupted change waits for a decision | banner; keep or take back | `/operations/pending`, `…/resolve` | open |

Not here: the purchase history of one card is on the card page, products and openings under Cards (`PARITY-g1.md`, `PARITY-g2.md`).
