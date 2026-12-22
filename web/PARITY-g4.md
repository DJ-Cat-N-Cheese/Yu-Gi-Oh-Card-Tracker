# Nothing lost: system (screen group G4)

Every function of the old pages, where it is now, and its test. "Open": not built yet.

Tests: U = `web/e2e/system/updates.spec.ts`, Q = `web/e2e/system/questions.spec.ts`, A = `tests/test_catalog_answers.py`,
J = `tests/test_catalog_job.py`, R = `tests/test_catalog_repair.py`. "Foundation": a component of the foundation that is placed here.

## /settings: settings page (`src/ui/settings.py`)
| Old function | Now | State, test |
|---|---|---|
| Display language of the cards | Settings, General | open |
| Cards per page, deck builder and bulk add | The lists load on while scrolling; the values stay in the API | open: say so in "Differences" |
| User name, change the password, other sessions end | Settings, Account | open |
| API keys: list with start of the key, rights, created, last used, expiry, state | Settings, Assistants and API | open |
| Create a key with name, rights, expiry; shown once, copy | Settings, Assistants and API | open |
| Revoke a key | Settings, Assistants and API | open |
| Download a backup, with or without pictures; what is not in it because of its name | Settings, Backup | open |
| Restore: choose a file, replace or only add, what is in it and what is there now, restore, report | Settings, Backup | open |
| Import old change logs | Settings, Data | open |
| Live and preview price settings | Settings, Prices | open |
| Download set list and set pictures; Yugipedia set pictures | Updates, Do it by hand | open: foundation |
| Generate a sample collection | Settings, Data | open: foundation |

## /updates: card database update (`src/ui/catalog_update_card.py`)
| Old function | Now | State, test |
|---|---|---|
| Check for updates by hand | Updates, Check now; new cards and printings come by themselves | open, U |
| Status and last result | Updates | open, U |
| Differences by kind, language, rarity; only flagged | Questions, grouped by kind; only what is not certain is asked | open, Q |
| Select safe, apply selected | What is certain is applied by itself; the rest is answered one by one or as a group | open, Q |
| Undo last apply | Undo in the note and on every update | server A; page open, Q |
| Download everything again without a check, one language | Updates, Do it by hand | open |
| Doubled card numbers, merge them, undo | Updates, Do it by hand | open |

## /updates: card pictures (`src/ui/image_sync_card.py`)
| Old function | Now | State, test |
|---|---|---|
| Check without downloading, download what is missing, also large ones, stop | Updates, Do it by hand | open |
| Progress | Updates | open |
| Report: found, missing with the reason, sources | Updates, Do it by hand | open |

## /catalog: card database editor (`src/ui/db_editor.py`)
| Old function | Now | State, test |
|---|---|---|
| Printings, cards, sets as three views; tiles or list; search, sort, direction, filters, pages | Card database | open |
| New card from a Yugipedia address, with preview and choice of printings | Card database, Add | open |
| Change name, text, type, values; add, change, delete a printing; picture of a printing; Cardmarket address | Card database, card | open |
| One picture for several printings, new printings with another picture | Card database, card | open |
| Rename the start of a set code, add a rarity to a whole set, delete a set | Card database, set | open |
| Import prices: YGOPRODeck, Cardmarket price file and product list, local files, address of a product | Updates, Do it by hand; Cardmarket and YGOPRODeck prices also come by themselves | open: foundation |
| Update all prices, with progress | Updates, Check now | open, U |
| Earlier edits of the catalog: result of the migration, possible deletions, drop an edit | Card database, own changes | open |

## New
| Function | Where | Test |
|---|---|---|
| Schedule, next try, last result and error of every update | Updates | open, U |
| Switch for everything, for the card database, for each source | Updates | open, U |
| Everything an update changed, with undo | Updates, What changed | server J; page open, U |
| What was corrected, with undo | Updates, What changed | server R; page open, U |
| Questions with pictures, "keep mine" for a whole group, undo | Questions | server A; page open, Q |
