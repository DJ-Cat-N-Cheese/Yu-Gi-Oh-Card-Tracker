# What the old pages can do, and where it is now: cards, card page, storage, sets, adding by hand, home

Nothing may be lost. A line is done when its last column names a test of the **screen**.

- **base**: rule or route exists with a test, the screen does not exist yet
- **open**: nothing built for it yet
- **by eye**: built and looked at, no test of the screen

## Still open

Found by comparing the old pages with this app once more. The lines below may say "done" for the rest of the same function.

| Id | What is missing | Page |
|---|---|---|
| C-02 | Share in percent of each rarity, condition, language | Home |
| C-04, C-05 | Search by the name of a storage, by a part of a rarity | Cards |
| C-06 | From a tile or line straight to its place in Storage | Cards |
| C-07 | Level, card type and race in the list, by choice | Cards |
| C-09 | Any set code and rarity for a copy in "Edit copy" | Card page |
| C-10 | What was paid for each printing, with condition and edition | Card page |
| C-11 | Right click takes a copy out or puts one in | Storage |
| C-12, C-13 | The order of the storages and of the cards in one is remembered | Storage |
| C-14 | Condition, edition, set code, rarity and language on the slot | Storage |
| C-16, C-17, C-18 | Dragging in and out, right click adds one or takes one out | Add by hand |
| C-20, C-21, C-22 | "1st edition", the ticked values of "Change all" and both orders are remembered | Add by hand |
| C-23, C-24 | Import of a set by link reachable from Sets; a set without a picture shows its rarest cards | Sets |
| - | After 60 minutes without input the scan page has to lead to Home (builder of G2) | Home |

## Hand-back 1: collection (`/cards`)

| Old function | New place | Status |
|---|---|---|
| By card (Consolidated), by printing (Collectors) | Switch with both numbers | `e2e/app/cards.spec.ts`, `e2e/cards/collection.spec.ts` "own scans are on the tiles" |
| Choose, create, rename, delete, export a collection | Menu of the collection in the bar at the top, also with only one or none. Everything as JSON (Import reads it again), a table as CSV. New: Undo for renaming and deleting; scans, purchases, value history, undo log and the last choice go along | done, `e2e/cards/whole.spec.ts`, `test_deleted_collections.py`, `test_card_scans.py` |
| Merge two collections: storages with the same name, two prices | `/collections/merge`, from the menu of the collection and beside "Import"; new: Undo, "Delete the two old ones" (scans and purchases follow the copies) | done, `e2e/cards/merge.spec.ts`, `tests/test_api_merge.py` |
| View across all collections, view of no collection | Chooser at the top; all together is only for looking | done, `e2e/app/wishes.spec.ts` "all collections", `e2e/cards/collection.spec.ts` "with all collections". "No collection" on Sets and Decks only; here "All cards" does the same |
| Search by name, set, passcode, rarity, storage | Search field | Name, set, passcode: `e2e/app/cards.spec.ts`, `query.test.ts`. **open**: storage (C-04), a part of a rarity (C-05) |
| Sort by name, ATK, DEF, level, newest, price, copies, set code; both directions | Sort menu, "Reversed" | `e2e/app/cards.spec.ts`, `query.test.ts` |
| Owned / all cards; new: not owned | First chip | `e2e/app/cards.spec.ts`, `query.test.ts` |
| Tiles, list | "What is shown" | `e2e/cards/collection.spec.ts` "as a list" |
| Undo the last change | Note after a change, "More" | `e2e/cards/collection.spec.ts` "several are moved" |
| Value, cards, printings, copies; the value and prices can be hidden | Figures, "What is shown" | `e2e/cards/collection.spec.ts` "as a list". The numbers of cards, printings and copies cannot be hidden: they are the labels of the switch |
| Old settings `collection_show_*` and "Show Price Preview" (what the header and the tiles show) | "Prices and value" in the menu "More" of Collection switches the total value and the price on tiles together, and is remembered. Breakdowns by rarity and language: behind the arrow beside the figures, so nothing needs hiding | `e2e/cards/collection.spec.ts` "as a list", "the figures open". Different: value and tile prices no longer apart; the numbers of cards, printings and copies always show; the old stored choices are not taken over |
| Rarities, languages and conditions as a breakdown | Arrow beside the figures | `e2e/cards/collection.spec.ts` "the figures open", `src/areas/cards/cards.test.ts` |
| Filter: set, rarity, price | Chips, "More filters" | `e2e/cards/collection.spec.ts` "every filter", `query.test.ts` |
| Filter: copies owned, storage, language, condition, edition | Same, group "My copies" | `e2e/cards/collection.spec.ts` "every filter", `query.test.ts` |
| Filter: card type, attribute, monster type, spell and trap type, archetype, group, ability, level, link number, scale, ATK, DEF | Same, groups for the card | `query.test.ts` (each rule), `e2e/cards/collection.spec.ts` "every filter on the card itself" |
| New: link arrows, cards without a price | "More filters" | `query.test.ts`, `test_app_data_api.py` |
| Reset the filters | Cross on each chip, "Clear filters" | `e2e/cards/collection.spec.ts` "every filter", `e2e/app/cards.spec.ts` |
| Tile: picture, copies, flag, name, storage and position, condition, edition, set code, rarity, price | Tile, words on hover or hold, list | `e2e/cards/collection.spec.ts` "as a list", `e2e/app/cards.spec.ts`. Level and type: card page |
| Resting the mouse shows the card large | Same, only with a mouse | `e2e/cards/collection.spec.ts` "the mouse resting" |
| From a tile to its storage | Filter "Storage", place in the list | done, `e2e/storage/storage.spec.ts` "a binder opens" |
| Number of results, pages | Switch, one long list | `e2e/app/cards.spec.ts` |
| Export what is shown, CSV and JSON | "More" | `e2e/cards/collection.spec.ts` "what is shown can be saved", `src/areas/cards/cards.test.ts` |
| New: select several, move, remove | "More", bar below | `e2e/cards/collection.spec.ts` "several are moved", `src/areas/cards/cards.test.ts` |
| New: pictures of exactly this printing, "My scans" only when chosen | "What is shown" | `e2e/cards/collection.spec.ts` "own scans are on the tiles", `src/areas/cards/cards.test.ts` |

## Hand-back 1: card page (`/cards/:id`)

| Old function | New place | Status |
|---|---|---|
| Large picture with its source | Gallery; the catalog picture opens, never a scan | `e2e/card/card.spec.ts` "the catalog picture opens" |
| Type, attribute, monster type, archetype, level, rank, link number and arrows, ATK, DEF, scale, type line, text | "Card text", in every language of the server, starts in the one of the settings | `e2e/card/card.spec.ts` "the printings can be searched", `e2e/app/cards.spec.ts` |
| Copies: all, per printing, per storage | "My copies" | `e2e/card/card.spec.ts` "copies are edited", `e2e/app/cards.spec.ts` |
| Facts of the printing: owned, set, code, rarity, language, condition, edition | Below the title, "My copies" | `e2e/app/cards.spec.ts`, `e2e/card/card.spec.ts` "the view of a printing" |
| Market prices with source and day | "Prices today" | `e2e/app/cards.spec.ts`, `e2e/card/card.spec.ts` "prices of today" |
| What was paid: purchases, sum, average cost | "What you paid" | `e2e/card/card.spec.ts` "prices of today" |
| New: price history per printing | Below | `e2e/app/cards.spec.ts` |
| All printings with code, name, rarity, price | "Printings" | `e2e/card/card.spec.ts` "the printings can be searched" |
| Add, take out, remove copies; language, set, rarity, condition, storage, position, edition, artwork, number | Plus and minus, "Add copy", "Edit copy" | `e2e/card/card.spec.ts` "copies are edited", `e2e/app/cards.spec.ts` |
| A copy like this exists already: merge or cancel | "Edit copy": "Count together" | `e2e/card/card.spec.ts` "a copy that becomes equal" |
| Add to a deck: number, Main, Extra, Side | "Add to deck" | `e2e/card/card.spec.ts` "copies go into the chosen part" |
| Add artwork: link, file, pasted, or one that the card has already; normal and large | "More" | `e2e/card/card.spec.ts` "back closes" (window), `test_pictures_api.py`, `test_remote_picture.py` |
| Correct the card, also ATK, DEF and level | "More" | `e2e/card/card.spec.ts` "an own price" |
| New: enter a price of one's own | "More" | `e2e/card/card.spec.ts` "an own price" |
| New: own scans, compare, move to a copy, delete, bring back | Gallery, "Deleted scans" | `e2e/card/card.spec.ts` "a scan can be compared" |
| New: scans of exactly the printing or copy that is open | Gallery | `e2e/card/card.spec.ts` "the view of a printing" |
| New: a scan of a copy that is gone says "Sold on 5 Dec 2026", "Lost", "Given away", "Damaged" or only "Removed", and stays; the Undo of the sale takes it back | Gallery, strip, large view | `e2e/card/card.spec.ts` "a scan of a sold copy", `test_scan_departures.py` |
| New: Undo for "Add artwork" | Note after adding. The picture file stays in the images folder | `e2e/card/card.spec.ts` "an added artwork", `test_artwork_undo.py` |
| An own picture as a new artwork while reviewing a scan (`review_artwork.py`): file, another artwork, new printing or instead of the present one, used for recognition | "Add artwork"; nothing missing. "Use as my picture" is gone by the owner's decision | done, the lines on "Add artwork" |

### The owner's 21 concepts on both pages

"By eye" means looked at in the screenshots at 390 and 1440 px, without a test.

| Concept | Collection | Card page | Checked |
|---|---|---|---|
| 1 Microinteraction | Press, chips, bar slides in | Count changes at the press | `e2e/app/cards.spec.ts` "several quick presses" |
| 2 Progressive disclosure | Four chips, the rest in "More filters" | Tabs, "More" | `e2e/cards/collection.spec.ts` "every filter" |
| 3 Microcopy | "Move 3 copies to", "Show 3 printings" | "Add 2", "Bring back" | `e2e/cards/collection.spec.ts`, `e2e/card/card.spec.ts` |
| 4 Signifier | Chips and arrow visible without hovering | Plus, minus, pencil, "Enlarge" | by eye |
| 5 Optimistic UI | View choices at once; moving and removing wait for the answer | Number of copies at once, "Try again" after a refusal | `e2e/app/cards.spec.ts` "after a refusal" |
| 6 Skeleton | Tiles, figures and filter bar in final size | Picture, chart, rows | `e2e/app/cards.spec.ts` "while loading", `steady.spec.ts` |
| 7 Perceived performance | Windows loaded when needed; small pictures first | Small picture first, then large | no time measured |
| 8 Smart defaults | View, sorting and look are kept; storages used last come first | "Add copy" keeps language, condition and storage; the printing stays open unless chosen | `e2e/app/cards.spec.ts` "Add copy takes over", `e2e/cards/collection.spec.ts` "as a list" |
| 9 Inline validation | "Enter a name" at the field | "Enter an amount, for example 12.50" | `e2e/cards/collection.spec.ts` "several", `e2e/card/card.spec.ts` "an own price" |
| 10 Forgiving format | Search: codes without hyphen, small typing errors | Price "12,50" and "12.50" | `query.test.ts`, `e2e/card/card.spec.ts` "an own price" |
| 11 Reversibility | One Undo for everything moved or removed, no question before | Undo for number, edit, scan | `e2e/cards/collection.spec.ts` "several", `e2e/card/card.spec.ts` |
| 12 Direct manipulation | Tick several and act; nothing to drag here | Zoom by pinch and buttons, arrows between pictures | by eye; pinching not tested |
| 13 Spatial continuity | The place in the list is kept when coming back | Tab and printing stand in the address | `components.spec.ts`, `e2e/app/cards.spec.ts` |
| 14 Haptic feedback | Does not apply: nothing is recognised or dropped here | Does not apply | - |
| 15 Empty state | No cards, no match, loading failed: each with its next step | "You have no copy of this card." | `e2e/app/cards.spec.ts` "a failure says so" |
| 16 Contextual help | Every mark has its words on hover, focus and hold | Same | `components.spec.ts` |
| 17 Chunking | Filters in groups that fold | Prices, purchases, facts as parts | `e2e/cards/collection.spec.ts` "every filter" |
| 18 Visual hierarchy | Cards first; one main button only while selecting | One main button, "Add copy" | by eye |
| 19 Recognition | Options with counts, flags and stamps; storages as a list | Pictures of printings and copies to choose from | `e2e/cards/collection.spec.ts` "the figures open" |
| 20 Wayfinding | Filters, view and sorting in the address | Printing and tab in the address; back closes a window first | `e2e/app/cards.spec.ts`, `e2e/card/card.spec.ts` "back closes" |
| 21 Scent | "What this consists of", numbers on both switches | "Printings 78", "My copies 4", "Deleted scans 2" | `e2e/card/card.spec.ts`, `e2e/app/cards.spec.ts` |

## Hand-back 2: storage (`/storage`)

Compared line by line with `src/ui/storage.py`. Tests: `e2e/storage/storage.spec.ts` unless something else stands there.

| Old function | New place | Status |
|---|---|---|
| List with picture, name, type, number of cards, description; sort by name or number, both directions | Storages | done, "the storages are found" |
| Picture: own photo, else the set of a sealed product | Same; without both the three most valuable cards inside | done |
| New, edit: name, type, description, layout, pages, rows, columns, sections, photo | Window "New storage", "Edit" | done, "a storage is made" |
| Type "Sealed Product" with its set | Sealed products have pages of their own; a storage of this type keeps its type and set | page: `/sealed`, `PARITY-g2.md`, builder of G2 |
| Delete, with the choice what happens to the cards | Window; Undo brings it back | done, "a storage is made" |
| Sections with their numbers, "No Divider" | Tabs of the box | done, "a box" |
| Search, also by position; all filters | Search and filters of the storage | done, "a binder opens", `query.test.ts` |
| Sort with position, quantity, newest and so on, both directions | Menu "Sort" | done, `layout.test.ts` |
| Order remembered for next time | Remembered for the storages and for the cards in them, on every device; the address comes first. Until one is chosen a binder starts by position, everything else by name | done, "the order of the storages" |
| "In Storage" off: cards in no storage, put them in | Menu "Cards": "In no storage"; tile for them on the list | done, "a box" |
| Binder: pages, slots, slot labels, empty slot, target slot; or as a list | Binder pages, "List". Language, condition, edition and code on the slot, off with "Signs on the cards" under the eye; the rarity in the bubble | done, "a binder opens", "the slots show" |
| Cards in the binder without a slot | Below the pages; "Fill free slots in order" | done |
| Click a card to set page and slot, section or free text; clear | "Move" and then the place; free text in "Edit copy" on the page of the card | done, "Move", `e2e/card/card.spec.ts` |
| Right click takes one copy out or puts one in | The same, with one Undo; a slot with several kinds asks which. By button, keyboard and touch: "Move", choose, "Take out" or "Put in here" | done, "the right button" |
| Link to a place (`location`, `position`) | `/storage/<name>?at=P3-S5`: marked on the page and in the list; a section opens its tab | done, "a binder opens", "a link to a place" |
| Other collection | Chooser at the top | done |
| Undo | "More", message | done, "Move" |
| Resting the mouse shows the card large | Same | done, `e2e/cards/collection.spec.ts` "the mouse resting" |

## Hand-back 2: adding by hand (`/add`, `/add/collection`)

Compared line by line with `src/ui/bulk_add.py` and `structure_deck_dialog.py`. Tests: `e2e/add/add.spec.ts` unless something else stands there.

| Old function | New place | Status |
|---|---|---|
| Target collection, and a new one | Line "New in ...", "Change" | done, "new copies" |
| New copies: language, condition, storage, remembered | Same window; remembered on every device | done, "new copies" |
| New copies: 1st edition, remembered | Same window; remembered on every device, and always in words above the cards | done, "1st edition, the order" |
| All printings, one per language group | Same, in the language of new copies | done, `copies.test.ts` |
| Search, all filters, sort with direction | Above the cards; the order is remembered, for all cards and for the whole collection apart | done, `query.test.ts`, "1st edition, the order" |
| Add one: click, right click or dragging | A tap, a right click, or dragging it to "Added now" (mouse, from 1100 px); the button on the picture opens the card | done, "a tap adds", "with a mouse" |
| Add with quantity and other values from the window of the card | "Add copy" on the page of the card | done, `e2e/app/cards.spec.ts` |
| A card without a known printing, added as "N/A", Common | Named above the cards; added on its page with the code printed on it | decision: no invented code |
| Add all shown, with a question; a warning without a filter | "Add all"; no question but one Undo; without a filter the number has to be typed | done, "all that is found" |
| Collection beside it: search, filters, sort, one less, remove | "Added now" beside the cards; everything on "Whole collection". One less: the stepper, a right click, or dragging the line back to the cards | done, "the whole collection", "with a mouse" |
| Change all shown: language, condition, 1st edition, storage, each if ticked | "Change all", each with "Keep"; what was chosen is remembered | done, "the whole collection", "1st edition, the order" |
| Remove all shown | "Remove all"; one Undo | done, "the whole collection" |
| Structure deck: choose, contents, how many, missing cards, note about promo cards | Window "Structure deck" | done, "a structure deck", `tests/test_api_add.py` |
| Undo | "More", message | done |
| Resting the mouse shows the card large | Same | done |

## Hand-back 3: sets (`/sets`)

| Old function | New place | Status |
|---|---|---|
| Search; sort by day, name, number of cards; ranges of days and cards | Sets, filters | done, `e2e/sets/sets.spec.ts` "search, order and limits" |
| Tile: picture, code, number of cards, name, day | Tile | done, "the newest set is first" |
| Set: name, code, number, day, how complete, owned of all; which cards count as owned | Set page | done, "a set shows what is there", "without a collection", "all collections count together" |
| Sort, owned only, by card or printing, filters | Set page | done, "a set shows what is there", "by card" |
| Add a card, with the choice of the collection | The plus opens "Add copy"; "Add cards" opens Add by hand with this set | done, "the plus on a missing card", "all cards of a set" |
| Resting the mouse shows the card large | Same | done, `e2e/sets/sets.spec.ts` "the mouse resting" |
| Import a set by link with a preview | Card catalog, "Add by link" | builder of prices and catalog, `PARITY-g4.md` |

## Hand-back 3: home (`/`)

| Old function | New place | Status |
|---|---|---|
| Collection | Header; on a phone it is chosen on Cards, Storage, Sets, and Home names it. New: all collections together | done, `e2e/home/home.spec.ts` "without cards" |
| Cards and printings owned, of how many, in percent; copies; value | Figures | done, "value, what came in" |
| Purchases: spent, orders, this month, per currency | Money | done, "what waits and what was spent", `tests/test_home_api.py` |
| Ways to all pages, documentation, GitHub | Menu, System | foundation, `e2e/app/shell.spec.ts` |
| Rarity, condition, language as charts, small parts folded | "What you own": the first five, the others under "N more", nothing is lumped into "Other" | done, "value, what came in" |
| New: what came in this week, what waits, value | Home | done, "copies from another device", "on a slow line" |
| After 60 minutes without input the scan page goes home | Short note on Home, at `/?scan=closed` | Home: done, "what waits". **open**: the scan page has to lead there; G2 is adding it (`e2e/scan/scan.spec.ts` "after an hour without input") |

## Faults of the old pages that must not come back

| Fault | Test |
|---|---|
| Resetting the filters also cleared the search and "Owned" | `query.test.ts` "[S1, A3, A4]" |
| Filters were lost on reload | `query.test.ts` "survives a reload" |
| Cards above €1,000, skill cards and tokens were hidden without a word | `query.test.ts` "limits" |
| Set and rarity were tested on any printing, not on the owned one | `query.test.ts` "copies" |
| Removing from a storage needed a right click | `e2e/storage/storage.spec.ts` "a box: sections, ... and taking out" |
| Without a collection every set was 100 % complete | `e2e/sets/sets.spec.ts` "without a collection nothing counts as owned" |
