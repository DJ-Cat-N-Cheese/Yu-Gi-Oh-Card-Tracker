# Nothing lost: system (screen group G4)

Every function of the old pages, where it is now, and its test. "Open": not built yet.

Tests: U = `web/e2e/system/updates.spec.ts`, Q = `web/e2e/system/questions.spec.ts`, A = `tests/test_catalog_answers.py`,
S = `web/e2e/system/settings.spec.ts`,
C = `web/e2e/system/catalog.spec.ts` (what is stored: `tests/test_catalog_edits.py`),
J = `tests/test_catalog_job.py`, R = `tests/test_catalog_repair.py`. "Foundation": a component of the foundation that is placed here.

## /settings: settings page (`src/ui/settings.py`)
| Old function | Now | State, test |
|---|---|---|
| Display language of the cards | Settings, General | done, S |
| Cards per page, deck builder and bulk add | The lists load on while scrolling; the values stay in the API | done on purpose: see `docs/Settings.md` |
| User name, change the password, other sessions end | Settings, Account | done, S |
| API keys: list with start of the key, rights, created, last used, expiry, state | Settings, Assistants and API | done, S |
| Create a key with name, rights, expiry; shown once, copy | Settings, Assistants and API | done, S |
| Revoke a key | Settings, Assistants and API | done, S |
| Download a backup, with or without pictures; what is not in it because of its name | Settings, Backup | done, S |
| Restore: choose a file, replace or only add, what is in it and what is there now, restore with progress, report, go back to the data from before | Settings, Backup | done, S |
| Import old change logs | Settings, Data | done, S |
| Live and preview price settings | Collection, menu More, "Prices and value" | G1: `web/PARITY-g1.md` |
| Download set list and set pictures; Yugipedia set pictures | Updates, Do it by hand | open: foundation |
| Generate a sample collection | Settings, Data | open: foundation |

## /updates: card database update (`src/ui/catalog_update_card.py`)
| Old function | Now | State, test |
|---|---|---|
| Check for updates by hand | Updates, Check now; new cards and printings come by themselves | done, U |
| Status and last result | Updates | done, U |
| Differences by kind, language, rarity; only flagged | Questions, grouped by kind; only what is not certain is asked | done, Q |
| Select safe, apply selected | What is certain is applied by itself; the rest is answered one by one or as a group | done, Q |
| Undo last apply | Undo in the note and on every update | done, A, Q, U |
| Download everything again without a check, one language | Updates, Do it by hand | done, no browser test |
| Doubled card numbers, merge them, undo | Updates, Do it by hand | done, no browser test |

## /updates: card pictures (`src/ui/image_sync_card.py`)
| Old function | Now | State, test |
|---|---|---|
| Check without downloading, download what is missing, also large ones, stop | Updates, Do it by hand | done, no browser test |
| Progress | Updates | done, no browser test |
| Report: found, missing with the reason, sources | Updates, Do it by hand | done, no browser test |

## /catalog: card database editor (`src/ui/db_editor.py`)
| Old function | Now | State, test |
|---|---|---|
| Printings, cards, sets as three views; tiles or list; search, sort, direction, filters, pages | Card catalog | done, C (tiles and pages: see below) |
| New card from a Yugipedia address, with preview and choice of printings | Card catalog, Add by link | done, C |
| Change name, text, type, values; add, change, delete a printing; picture of a printing; Cardmarket address | Card catalog, the chosen card or printing | done, C |
| Order and tiles or list are remembered (C-26, C-27) | Card catalog, for each list; `useChoice` | done, C |
| Add artwork from a file, a link or the clipboard, with another file for the large view (C-28, C-29) | Card catalog, Add artwork; as on the card page | done, C, `tests/test_catalog_edits.py` |
| The file with the own changes is damaged, refreshing waits (C-25) | Note on Card catalog and Updates, "Use the last good copy" with Undo | done, U |
| One picture for several printings, new printings with another picture | Card catalog, the chosen card or printing | done, C |
| Rename the start of a set code, add a rarity to a whole set, delete a set | Card catalog, Sets | done, C |
| Import prices: YGOPRODeck, Cardmarket price file and product list, local files, address of a product | Updates, Do it by hand; Cardmarket and YGOPRODeck prices also come by themselves | open: foundation |
| Update all prices, with progress | Updates, Check now | done, U |
| Earlier edits of the catalog: kept edits by kind, "Use the source", possible deletions, "Open all again" (C-30) | Card catalog, Changed, From the old version | done, C (kept edits); possible deletions: no browser test |

The lists load on while scrolling instead of turning pages. They show the English database; the language is chosen in the form of a card.
A set can also be added by link, and a printing by its number in Sets.

## New
| Function | Where | Test |
|---|---|---|
| Schedule, next try, last result and error of every update | Updates | U |
| Ban lists: date of the TCG list, weekly by themselves, Check now | Updates, Kept current | U, `tests/test_honest_requests.py` |
| Card pictures: how many are missing, Check now, Download missing | Updates, Kept current | U (shown) |
| Old scans: how many have no printing | Updates, Kept current | U (shown); the job `scan_match` that matches them is not in this branch: scan builder |
| What was not taken over, each with the reason: not released, not confirmed, own change, no rarity (C-41) | Updates, What changed | U, `tests/test_catalog_auto.py` |
| Tick single questions of a group and answer them together (C-40) | Questions | Q; vitest `updates.test.ts` |
| Switch for everything, for the card database, for each source | Updates, Switches | U |
| Everything an update changed, with undo | Updates, What changed | J, U |
| What was corrected, with undo | Updates, What changed | R, U |
| Everything changed by hand in one list, each with a way back; Undo after every change | Card catalog, Changed | C, `tests/test_catalog_edits.py` |
| Questions with pictures, "keep mine" for a whole group, undo | Questions | A, Q; vitest `updates.test.ts` |
| Collected price days, their size, when old files go | Updates, Price history | U (opens), `tests/test_price_thinning.py` |

Questions show the catalog picture and, if there is one, the own scan of the printing.
