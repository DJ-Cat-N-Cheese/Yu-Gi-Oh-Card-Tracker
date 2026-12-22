# What the older money pages do and where it is now

Every line says where it goes. "Route" names what the page asks. Status: page (built, with a browser test in `e2e/money`), built (without a browser test of its own).

Addresses: `/money` profit and loss, `/money/purchases` purchases and sales, `/money/purchases/:id` one entry, `/money/check` missing and damaged entries.

## Purchases (`src/ui/purchases.py`)
| Older function | New place | Route | Status |
|---|---|---|---|
| List of the orders, newest first | Purchases and sales: one list with sales, expenses and losses; older ones on request | `GET /money/entries`: also orders that are only a note, which `/ledger/transactions` cannot show | page |
| Filter by platform | chip Platform with the platforms that are there; in the address | the same | page |
| Search seller, order, card | search field; also note and set code | the same | page |
| From, to | chip Date; says how many entries without a date it leaves out | the same, `without_date` | page |
| Number of orders | under the title | the same, summed by the server | page |
| Spent per currency, items and orders | under the title, one figure per currency, never added up; "Order in another currency" lists them | the same | page |
| Totals follow the search too | the same figures follow every filter | the same | page |
| Date, platform, seller, order number, number of items, total | row; order number when it is open | the same | page |
| "No date" | row says "No date" and "not counted" | the same | page |
| "import undone" | mark on the row, and that it counts nowhere when it is open | the same | page |
| Open an order: item, printing, condition, language, edition, quantity, unit price, line total, collection | row opens in its place; the same on its own page | the same | page |
| Items, shipping, fees, total | below the lines | the same | page |
| Stated total other than items, shipping and fees | the stated one counts; the entry shows the difference; an edit keeps it unless the field is changed | `stated_total`, `stated_difference` | page |
| Sealed lines: product name in the column of the item; "—" for a line without a collection | the name of the product; the place is only named where there is one | the same | page |
| Received on | below the lines; Edit | `PUT /money/entries/{id}` | page |
| Notes | below the lines; Edit | the same | page |
| Attachments (kept with an order, the page never opened them) | PDF opens the file | `GET /money/entries/{id}/documents/{number}`, as a download | page |
| Import a Cardmarket order | Import order | the page `/import` | page |
| Opened from the purchase history of a card: one order, "Show all orders" | `/money/purchases/:id` with a way back to the list | `GET /money/entries/{id}` | page |
| Delete: keep the cards | question with two choices; says how many copies stay | `DELETE /purchases/{id}?release_sales=true`; removes its price points too | page |
| Delete: remove the cards too, only if the order added some | second choice; if it added none there is no question, only what happens | the same | page |
| Copies already sold or gone: warnings | in the question, and what could not be removed in the message | the same | page |
| Refused while an opening uses its copies | the question says why, with links to the openings; sales stay and lose their cost | the same | page |
| Order whose import was undone: only the note goes | said in the question | the same | page |
| Card taken out again after it arrived with an order (new) | mark on the row and the line; it still counts as received | `taken_out` | page |
| Result of deleting, number of cards removed | message with Undo; what Undo could not bring back (a price, a second order with the number) stays on the screen | `POST /undo`, `warnings` | page |
| Older addresses: `/purchases`, `/purchases?order=<id>`, the links of the card page | lead to the list and the entry; the entry answers to the id of the order and to its id in the ledger | `GET /money/entries/{id}` | page |
| "No purchases match" and the hint to import | no match: Clear filters; nothing yet: Import order, Add entry | | page |
| Loading failed | message with Try again | | page |

## The rest of the old order (`/purchases`, `purchases_service`)
| Older function | New place | Route | Status |
|---|---|---|---|
| Enter an order (only by program) | Add entry, Bought; says at its top and after saving that no cards are added | `POST /ledger/transactions` | page |
| Change an order (only by program) | Edit | `PUT /money/entries/{id}` with its revision from when the form was opened; after a change from elsewhere both states are shown, with "Use the other one" and "Save mine" | page |
| Change an order that is only a note, not moved or without a date | Edit; with a date it counts from then on | the same | page |
| Delete a sale, an expense or a loss | Delete, without a question, with Undo; says that cards taken out do not come back | `DELETE /ledger/transactions/{id}`, `warnings` | page |
| Order number recorded twice is refused | message with a link to the entry that is there, and "Save anyway" | `409`, `existing_id`, `allow_duplicate` | page |
| Moving the old list into the ledger, once | question on Purchases; opens what would happen to each order | `GET /ledger/old-orders`, `POST …/move` | page |
| Its totals before and after, per currency | in that window | the same | page |
| Its unclear orders with reasons | first in that window, each with its reason; what stays unclear can be opened and changed after moving | the same | page |
| Copies the collections do not have; new products it creates | in that window | the same | page |

## Ledger without a page so far (`src/cli.py ledger`, `/ledger`)
| Function | New place | Route | Status |
|---|---|---|---|
| Sales, with the copy that was sold and its cost | Add entry, Sold; "Which copy?" | `/ledger/transactions`, `GET /money/sale-options` | page |
| Take the sold card out of the collection | tick in the same form; asks which stack if there are several; the chosen collection of the page | `apply_to` | page |
| Expenses | Add entry, Expense | the same | page |
| Not received, lost, damaged, given away, money back | menu of an entry | `type=adjust` | page |
| Ordered copies arrive | "Arrived": a number for each line, at first all of them | `POST /money/entries/{id}/arrived` | page |
| What the seller changed after the order (new): other language or condition, another card, not available, added; tip, refund, other amounts | "Change order": every line opens its window; what happens to order, cards and money is shown before saving; one Undo. What had been ordered stays readable at the line | `POST /money/orders/change` | page: `changedOrders.spec.ts` |
| When an order was paid and sent, and its tracking code (new) | "Edit": beside the day of the order and the day it arrived. A day that nobody touches keeps the time of the document | "paid, sent and the tracking code are written by hand" |
| Another currency and its rate | field in the form, as other money for one euro; entry shows paid, rate with its day, euro | `fx_rate` | page |
| Opening amount for copies without a cost, with preview | button in the note on Profit and loss | `/ledger/opening-amount` | page |
| Profit and loss: in all, by month, product, single opening, set, card, collection | Profit and loss | `/ledger/results` | page |
| One collection | only the cards that lie in it: cost, value, difference, value over time; one line leads to All collections, where money, sealed products and openings are | `held_only=true` | page |
| What a result holds besides its columns (on the way, money back, no known cost) | small under each result, and once under the table | `on_the_way_cost`, `lost_result` and others | page |
| Collections that hold the same stacks: counted twice | note next to the figures | `overlaps` | built |
| Take back a change | message, History, Ctrl+Z | `POST /undo` | page |
| `ledger check` | banner on every money page if something is wrong; `/money/check` | `GET /ledger/status`, `/ledger/balance` | page |
| `ledger repair`: preview, choose between several entries, only up to the damaged line, take back later entries, accept what is lost | Check, administrators only | `GET, POST /ledger/repair` | page |
| `--accept-missing` | Check: "Leave them out" | `POST /ledger/missing/accept` | page |
| Damaged file is kept beside the ledger | said before repairing | the same | page |
| Copy of everything | link to Backup in Settings | `/settings` | built |
| Written by a newer version | banner: update the app, nothing is wrong with the data | `503 ledger_newer` | page |
| An interrupted change waits for a decision | banner; keep or take back | `/operations/pending`, `…/resolve` | page |
| Openings (`type=open`) | not in the list: they move no money. "Where these cards went" of an order and "Was it worth opening?" lead to them | `used_by`, `GET /openings` | page |
| "What you paid" on the card page (promised in PARITY-g1.md): purchases, sum, price of each, link to the order | card page; the link leads to the entry | `GET /ledger/results/…` | page |

Not here: products and openings are under Cards (`PARITY-g1.md`, `PARITY-g2.md`).

## The 21 concepts of `ux-rules.md`
| Concept | Where | Tested |
|---|---|---|
| Microinteraction | row turns its arrow, day in the chart, busy button | "is written, opened", "profit and loss" |
| Progressive disclosure | row opens in its place, four lines and "more lines", "More" in the form, shares of the opening amount | "is written, opened", "is corrected" |
| Microcopy | what a choice does stands beside it: "their cost becomes unknown" | "deleting an order" |
| Signifier | arrow on a row, underlined links, chips with a tick | axe in every test |
| Optimistic UI | does not apply: money waits for the server (`behaviour/values.md`) | "a lost answer" |
| Skeleton screen | list, figures, chart, form choices | not tested |
| Perceived performance | choices of a sale stay while the amount is typed; 50 entries at a time | "a sale names" |
| Smart defaults | today, Cardmarket, euro, the oldest copy that fits; never a price | "a sale names" |
| Inline validation | Save says what is missing, at the field; future day | "is written, opened" |
| Forgiving format | `52,40`, `1.1.2026` | "is written, opened", "the filters" |
| Reversibility | Undo after every change; Undo says what it could not bring back | all that save |
| Direct manipulation | slider in the chart | "profit and loss" |
| Spatial continuity | an entry opens where it stands; filters stand in the address | "the filters" |
| Haptic feedback | does not apply: no gesture on these pages | |
| Empty state | first use and no match, each with the next step | "is written, opened" |
| Contextual help | "Empty: not known", which copies are not counted and why | "profit and loss" |
| Chunking | figures in two panels, table by kind, five chips | "profit and loss" |
| Visual hierarchy | one large figure for each question, one main button | screenshots |
| Recognition over recall | picture and name of the card, purchases to choose from with date and seller | "a sale names" |
| Wayfinding | second row of the menu, address for each entry | "older links" |
| Scent of information | row says cards, costs, what is missing; chips carry counts | "ordered copies", "an expense" |
