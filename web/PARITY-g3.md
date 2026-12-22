# Nothing lost: decks (screen group G3)

Function of the old page, where it is now, and its test. "Server" and "logic" are built and tested; "screen" says which screen holds it.
State: deck list, editor, test hand, pull list and stats are built. "Screen" without a test means it was only looked at.

Tests: S = `tests/test_deck_summary.py`, C = `tests/test_api_decks_coverage.py`, D = `deck.test.ts`, L = `deckList.test.ts`, H = `testHand.test.ts` (in `web/src/areas/decks`); in the browser: `web/e2e/decks/list.spec.ts` and `editor.spec.ts`.

## Deck library (`src/ui/components/deck_library_view.py`)
| Old function | Screen | Server or logic, test |
|---|---|---|
| All decks, favourites, decks without a folder, each with a count | Decks, chips | `GET /decks?summary=true` S; `selectDecks` L |
| Nested folders with count, colour, icon and description | Decks, chips and menu | `GET /decks/tree` C; `flatFolders` L |
| Include subfolders | Find decks | `inside` L |
| New folder: name, parent, description, colour; new subfolder | Folder dialog | `POST /deck-folders` C; `folderPath` L |
| Rename a folder, change its colour | Folder menu | `POST /deck-folders/rename`, `PATCH /deck-folders` C; `renamedPath`, `folderColor` L |
| Delete a folder, keep the decks or delete them | Folder dialog; a folder with other files stays and the message says so. An empty one goes at once, with Undo | `DELETE /deck-folders?mode=` C, `test_a_folder_with_other_files_stays_and_says_so` |
| Search in name, folder, notes, format, tags | Decks, search | `selectDecks` L; new: also card names |
| Filter by tag, clear it | Find decks, tag on the deck | L |
| Sort: favourites and recent, name, changed, most owned, Main Deck size | Decks, sort | `SORTS` L |
| Grid or list | Decks, view | screen |
| Tile: cover, star, folder, name, format, counts, age, owned share, tags | Decks | S |
| Initials instead of a missing cover | Decks | screen |
| Favourite on and off | Deck menu, star | `PATCH /decks/{name}/metadata` S |
| Tags, format label, cover card (choose or default), notes | Deck details | S |
| Edit, playtest | Tap the deck, Play | screen |
| Duplicate, rename, move | Deck menu | C |
| Export as .ydk | Export dialog | C |
| Delete a deck | Deck dialog, no question, Undo | C, `test_a_deleted_deck_comes_back_whole` |
| Select, select all shown, clear; move several, delete several, say which failed | Selection bar | `POST /decks/bulk-move`, `/decks/bulk-delete` S |
| New deck, import file, import link, into the open folder | New deck dialog | `POST /decks`, `POST /decks/import` C, S; new: preview, keep both |

## Deck editor (`src/ui/deck_builder.py`)
| Old function | Screen | Server or logic, test |
|---|---|---|
| Choose folder and deck, open by link (with and without `.ydk`) | Decks, address | C |
| Count from a collection, one storage, cards without a storage, or none | Count cards from | S |
| Ban list, no list; last choice remembered | Which ban list | S; new: a choice per deck |
| Fetch the latest lists; get them if there are none | Which ban list | `POST /banlists/refresh`; test with the screen |
| Save ban list as | Save ban list as | `PUT /banlists/{name}` S |
| Forbidden, limited, semi-limited and points on each card, also in the search | Editor, search | `cards[].allowed, points` S, `GET /banlists/{name}` S |
| Points of the deck and the limit | Editor | S |
| Undo of the last change, also of an earlier visit | Editor | this visit: `undo` D; earlier: waits for `/undo` |
| Save, save as | Saved by itself; menu | `PUT /decks/{name}`, `POST .../duplicate` C |
| Move, new folder, delete | Menu | C |
| Export full or missing as YDK, CSV, JSON, Cardmarket wants to copy | Export dialog | `GET /decks/{name}/export` C |
| Card search, owned only, all filters, sort (name, attack, defence, level, newest, price, quantity, set code), direction, load more | Add cards | shared search of the web app; screen |
| Enter adds the first result; +M, +S; right click takes a copy out | Add cards, areas | `add`, `takeOut` D |
| Drag from the search, between and inside the areas, out of the deck | Editor | `add`, `move`, `takeOut` D |
| Wrong area: Extra Deck card in the Main Deck and the other way round | Note with undo | `sectionFor` D; rule S |
| More than 3 copies, or more than the list allows; full areas | Note, mark | D, S |
| Sort Main, Extra or Side Deck | Menu | `sorted` D |
| -1, info, +1 on a card; card window with printings, places and quantity | + and − on the stack (mouse, keyboard) and in the card window; card page | D; screen |
| Which copies are missing, per copy | Mark on the stack | `missingPerStack` D |
| Large card on hover: text, values, prices, storage | Card window (tap or click); prices on the card page | screen |
| Totals, ratio, types, hand traps, curve, top archetype | Stats | S |
| Test hand: new, draw one more, mulligan, what each card is, three chances with their counts, number of the shuffle, mulligans | Test hand | H; S |
| Pull list: by storage and place, tick off, open the storage or the place, missing with need and own | Pull list | `GET /decks/{name}/pull-list` S |
| Deck changed elsewhere while open | Take theirs, keep mine | server C; the page waits for R4-01 |
| Send unsaved changes before leaving or playing | Editor | screen |

## Differences on purpose
- "Allowed" is said only if the list was understood and everything was checked. Goat, OCG and cards without a known printing in the TCG: "within the limits of the list", with what was not checked.
- Own ban lists cannot have the name of an official list, and unknown values are refused.
- New deck folders cannot have characters other than letters, digits, spaces, - and _ ; the old page left them out silently, so two names could end in one folder. Folders that exist keep working under any name.
- A new deck never replaces one of the same name, also not one that differs only in case or in how accents are stored.
- A card dropped in the wrong area goes to the right one with a note and undo. The old page put it back.
- The archetype count leaves out the Side Deck, as in the approved design; the old page counted it.

- Dragging inside an area moves the whole stack; to another area it moves one copy.
- In "Add cards" a filter takes one value, not several.

## Drawn but not built
- "Suggestions" and "Build with your assistant": marked as proposals in the design.
- The deck as a list with swiping to the left: a card is taken out by −, by dragging it out or in its window.
- The bar of the chosen card under the Main Deck: a tap opens the card window, which has the same buttons.

## The 21 concepts for behaviour, decks
What applies on the deck screens. Shared behaviour (undo note, placeholders, saving, field checks, haptics, transitions) comes from the foundation. "Ready" means the logic or server part exists; every line is still to be checked on the screen.

| # | Concept | Where | Checked by |
|---|---|---|---|
| 1 | Microinteraction | A card lands on its stack, its number changes | screen |
| 2 | Progressive disclosure | Deck first; test hand, pull list and stats in tabs; ban list, folders and export in menus | this list |
| 3 | Microcopy | "Move 2 decks", "Delete folder and 4 decks" | all texts read |
| 4 | Signifier | Plus and minus visible on touch; drag handle | phone, no hover |
| 5 | Optimistic UI | Adding, taking out, moving, sorting, favourite, tags: at once, back to the true deck if saving fails. Not for importing | ready: `deck.ts`; connection cut |
| 6 | Skeleton screen | Deck rows, deck areas | layout shift |
| 7 | Perceived performance | Counts change in the browser; rules, price and chances follow from the server, the old ones stay until then | ready: `POST /decks/summary` |
| 8 | Smart defaults | Last collection, storage, ban list, sort and view; the open folder for a new deck | second visit; ban list and storage need a place in `Preferences` |
| 9 | Inline validation | Deck and folder names: taken, or a character that is not allowed | screen |
| 10 | Forgiving format | Deck link with or without `https://` and `www`; deck text pasted with empty lines and comments | text ready: `parse_ydk`; link open |
| 11 | Reversibility | Undo for every deck change. Deleting a deck asks nothing: "Blue-Eyes deleted" with Undo for 8 s (several deletions: one message, one Undo), which brings it back with folder, tags, notes, cover, favourite and ban list, byte for byte. A question only for a folder with decks in it (keep or delete them) | server ready: `test_a_deleted_deck_comes_back_whole`; cards: `undo`; message: screen |
| 12 | Direct manipulation | Drag from the search, between and inside the areas, out of the deck; the same with buttons and by keyboard. By finger: hold a card 250 ms to lift it. A tap always opens the card; "Move" starts selecting (card, then place). In the list view swipe left removes, with Undo | ready: `add`, `move`, `takeOut` |
| 13 | Spatial continuity | Back from a deck: same place, search and filters. The phone's back button closes an open card or dialog first | back button |
| 14 | Haptic feedback | Dropping a card | real phone |
| 15 | Empty state | No deck yet, nothing found, empty deck, no collection, loading failed | each one |
| 16 | Contextual help | One archetype per card, not checked, missing cost | screen |
| 17 | Chunking | Main, Extra, Side; pull list by storage | screen |
| 18 | Visual hierarchy | List: New deck. Editor: Add cards | 390 and 1440 px |
| 19 | Recognition over recall | Cover chosen from the pictures of the deck; tags already used are offered | ready: `allTags` |
| 20 | Wayfinding | Address for deck, folder and tab | reload |
| 21 | Scent of information | "Pull list 52", "11 missing, €36.30" | ready: summary |
