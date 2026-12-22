# Nothing lost: decks (screen group G3)

Function of the old page, where it is now, and its test. "Server" and "logic" are built and tested; "screen" says which screen will hold it.
State: only the server part and the logic exist; no screen has been built yet, so no line is finished.

Tests: S = `tests/test_deck_summary.py`, C = `tests/test_api_decks_coverage.py`, D = `deck.test.ts`, L = `deckList.test.ts`, H = `testHand.test.ts` (in `web/src/areas/decks`).

## Deck library (`src/ui/components/deck_library_view.py`)
| Old function | Screen | Server or logic, test |
|---|---|---|
| All decks, favourites, decks without a folder, each with a count | Decks, chips | `GET /decks?summary=true` S; `selectDecks` L |
| Nested folders with count, colour, icon and description | Decks, chips and menu | `GET /decks/tree` C; `flatFolders` L |
| Include subfolders | Find decks | `inside` L |
| New folder: name, parent, description, colour; new subfolder | Folder dialog | `POST /deck-folders` C; `folderPath` L |
| Rename a folder, change its colour | Folder menu | `POST /deck-folders/rename`, `PATCH /deck-folders` C; `renamedPath`, `folderColor` L |
| Delete a folder, keep the decks or delete them | Folder dialog | `DELETE /deck-folders?mode=` C |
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
| Delete a deck | Deck dialog | C |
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
| -1, info, +1 on a card; card window with printings, places and quantity | Bar of the chosen card, card page | D; screen |
| Which copies are missing, per copy | Mark on the stack | `missingPerStack` D |
| Large card on hover: text, values, prices, storage | Editor | screen |
| Totals, ratio, types, hand traps, curve, top archetype | Stats | S |
| Test hand: new, draw one more, mulligan, what each card is, three chances with their counts, number of the shuffle, mulligans | Test hand | H; S |
| Pull list: by storage and place, tick off, open the storage or the place, missing with need and own | Pull list | `GET /decks/{name}/pull-list` S |
| Deck changed elsewhere while open | Take theirs, keep mine | server C; the page waits for R4-01 |
| Send unsaved changes before leaving or playing | Editor | screen |

## Differences on purpose
- A card dropped in the wrong area goes to the right one with a note and undo. The old page put it back.
- The archetype count leaves out the Side Deck, as in the approved design; the old page counted it.
