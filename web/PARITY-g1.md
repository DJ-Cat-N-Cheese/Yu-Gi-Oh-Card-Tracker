# What the old pages can do, and where it is now: cards, card page, storage, sets, adding by hand, home

Nothing may be lost. A line is done when its last column names a test of the **screen**.

- **base**: rule or route exists with a test, the screen does not exist yet
- **open**: nothing built for it yet

## Hand-back 1: collection (`/cards`)

| Old function | New place | Status |
|---|---|---|
| By card (Consolidated), by printing (Collectors) | Switch | base: `query.test.ts` |
| Choose, create, rename, delete, export, merge a collection | Header, with the new collection dialog | base: routes in `test_api_storage_settings_coverage.py`; merge open |
| View across all collections, view of no collection | Header | open |
| Search by name, set, passcode, rarity, storage | Search field | base: `query.test.ts`, `quick.test.ts` |
| Sort by name, ATK, DEF, level, newest, price, copies, set code; both directions | Sort and view | base: `query.test.ts` |
| Owned / all cards | First chip | base: `query.test.ts` |
| Tiles, list | Toolbar | open |
| Undo the last change | Note after a change, toolbar | base: `UndoService` tests |
| Value, cards, printings, copies; each can be hidden | Figures | base: `query.test.ts` |
| Rarities, languages and conditions as a breakdown | "Breakdown" | open |
| Filter: set, rarity, price | Filters, Printing | base: `query.test.ts` |
| Filter: copies owned, storage, language, condition, edition | Filters, My copies | base: `query.test.ts` |
| Filter: card type, attribute, monster type, spell and trap type, archetype, group, ability, level, link number, scale, ATK, DEF | Filters, Card itself | base: `query.test.ts` |
| New: link arrows, cards without a price | Filters | base: `query.test.ts`, `test_app_data_api.py` |
| Reset the filters | Clear, one by one or all | base: `query.test.ts` |
| Tile: picture, copies, flag, level, name, type, storage and position, condition, edition, set code, rarity, price | Tile, list and what holding shows | open |
| Resting the mouse shows the card large | Same, only with a mouse | open |
| From a tile to its storage | Copies on the card page, list | open |
| Number of results, pages | Result line, one long list | base: `query.test.ts` (number) |
| Export what is shown, CSV and JSON | Menu | open |
| New: pictures of exactly this printing, "My scans" only when chosen | Sort and view | base: `pictures.test.ts`, `test_pictures_api.py` |

## Hand-back 1: card page (`/cards/:id`)

| Old function | New place | Status |
|---|---|---|
| Large picture with its source | Picture; the catalog picture opens, never a scan | base: `pictures.test.ts`, `test_pictures_api.py` |
| Type, attribute, monster type, archetype, level, rank, link number and arrows, ATK, DEF, scale, type line, text | Card text | open |
| Copies: all, per printing, per storage | Copies | base: `query.test.ts` |
| Facts of the printing: owned, set, code, rarity, language, condition, edition | Below the title, Copies | open |
| Market prices with source and day | Price | open |
| What was paid: purchases, sum, average cost | Price, "What you paid" | open |
| New: price history per printing | Price | open |
| All printings with code, name, rarity, price | Printings | open |
| Add, take out, remove copies; language, set, rarity, condition, storage, position, edition, artwork, number | Copies: plus and minus, "Add copy", "Edit copy" | base: routes in `test_api_storage_settings_coverage.py` |
| A copy like this exists already: merge or cancel | The form | open |
| Add to a deck: number, Main, Extra, Side | "Add to deck" | open |
| Add artwork: link, file, pasted; normal and large | Menu | base: `test_pictures_api.py`, `test_remote_picture.py` |
| Correct the card, also ATK, DEF and level | Menu | open (route exists) |
| New: own scans, move to a copy, delete, bring back | Gallery | base: `test_card_scans.py`, `test_pictures_api.py` |

## Hand-back 2: storage (`/storage`)

| Old function | New place | Status |
|---|---|---|
| List with picture, name, type, number of cards, description; sort in both directions | Storages | base: storage routes |
| New, edit: name, type, description, layout, pages, rows, columns, sections, picture, set | Dialog | base: storage routes |
| Delete, with the choice what happens to the cards | Dialog | base: storage routes |
| Sections with their numbers | Tabs | open |
| Search, sort, filters, in storage or not, undo | Toolbar | base: `query.test.ts` |
| Binder: pages, slots, slot labels, empty slot, chosen slot; or as a list | Binder | open |
| Cards in the binder without a slot, give them one | Strip in the binder | open |
| Move by dragging | Dragging, and a button | base: move route |
| Position: page and slot or text, clear | Dialog | base: edit and move routes |
| Remove from the storage (right click) | Selection bar, also by touch | base: move route |
| Add cards to a storage | "Add cards" | open |
| Resting the mouse shows the card large | Same | open |

## Hand-back 2: adding by hand (`/add`)

| Old function | New place | Status |
|---|---|---|
| Target collection, and a new one | Always visible | open |
| What new copies get: language, condition, edition, storage | "New copies: ..." | base: preferences |
| Library: search, sort, direction, filters, add one, add all shown | Left side | base: `query.test.ts`, batch route |
| Collection: search, sort, filters, change or remove all shown | Right side, selection bar with numbers | base: batch route |
| Warning when no filter is set | Same | open |
| Add by click, right click or dragging | Tap, info button, dragging | open |
| Structure deck: choose, contents, note about promo cards | Dialog | open |
| Undo | Note, toolbar | base: `UndoService` tests |

## Hand-back 3: sets (`/sets`)

| Old function | New place | Status |
|---|---|---|
| Search; sort by day, name, number of cards; ranges of days and cards | Sets, filters | base: `query.test.ts` (sets) |
| Tile: picture, code, number of cards, name, day | Tile | open |
| Set: name, code, number, day, how complete, owned of all; which cards count as owned | Set page | base: `query.test.ts` (sets) |
| Sort, owned only, by card or printing, filters | Set page | base: `query.test.ts` |
| Add a card, with the choice of the collection | Set page | open |
| Resting the mouse shows the card large | Same | open |
| Import a set by link with a preview | Updates (another builder) | not mine |

## Hand-back 3: home (`/`)

| Old function | New place | Status |
|---|---|---|
| Collection | Header | open |
| Cards and printings owned, of how many, in percent; copies; value | Figures | base: `query.test.ts` |
| Purchases: spent, orders, this month | Money | open |
| Ways to all pages, documentation, GitHub | Menu, System | not mine |
| Rarity, condition, language as charts | Breakdown | open |
| After 60 minutes without input the scan page goes home | Short note on Home that says why | open |

## Faults of the old pages that must not come back

| Fault | Test |
|---|---|
| Resetting the filters also cleared the search and "Owned" | `query.test.ts` "[S1, A3, A4]" |
| Filters were lost on reload | `query.test.ts` "survives a reload" |
| Cards above €1,000, skill cards and tokens were hidden without a word | `query.test.ts` "limits" |
| Set and rarity were tested on any printing, not on the owned one | `query.test.ts` "copies" |
| Removing from a storage needed a right click | open |
| Without a collection every set was 100 % complete | open |
