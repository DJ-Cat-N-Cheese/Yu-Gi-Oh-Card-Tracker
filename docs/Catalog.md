# Card database and local edits (catalog overlay)

The card database (`data/db/card_db.json`, `card_db_<lang>.json` for other languages) started as a
cache of [YGOPRODeck](https://db.ygoprodeck.com/api-guide/). The [automatic update](#automatic-update)
keeps it current. The [reviewed update](#reviewed-update-yugipedia-and-ygoprodeck) (API and assistants)
is for looking through old differences by hand.

## Duplicate passcodes

An old refresh left some cards twice in a card file: the same passcode as an OCG/YGOPRODeck copy and a
TCG copy, each with its own printings. On load the app logs them, and until they are merged:

* edits of such a card (**Card catalog** page, `PATCH /db/cards/{id}`, variant add/edit/delete) are refused, and
  `DELETE /db/cards/{id}` returns 409;
* the reviewed update neither proposes nor applies nor undoes anything for it.

`GET /api/v1/db/duplicates` lists each duplicated passcode with both copies, the field differences and
the printings. **Merge** (**Updates → Do it by hand → Cards listed twice**;
`POST /api/v1/db/duplicates/merge` with `dry_run: false`) makes one card per passcode:

* every printing of every copy, by variant id; a printing that repeats another one (same set code,
  rarity and artwork) is dropped only when no collection uses its variant id;
* every artwork;
* per field the value Yugipedia confirms (the update's cached Yugipedia list), else the non-empty one,
  else the first copy's. The merge works on the file as stored (base values), so local edits (overlay)
  still apply on top; the report shows the base name and, as `shown_name` / `local_edit_shown`, what a
  local edit keeps showing;
* a local printing edit of a dropped printing moves to the kept one with the same set code, rarity and
  artwork; one that is redundant (an add of a printing the card already has, a delete, a second edit) is
  removed. The merge result lists both under `overlay_printing_edits`.

The merge is in the history; `POST /api/v1/db/duplicates/undo` puts the base copies and those local printing edits back where they
were (a
card changed since the merge is left alone and listed under `kept`). Decks reference passcodes and
collections reference card id + variant id, so both stay valid.

## Automatic update

New sets, cards, artworks and rarities come by themselves, once a day, in every language you have a card database for
([Updates.md](Updates.md) has the jobs and switches; `src/services/catalog_updates.py`, rules in `catalog_auto.py`). The app
does not wait for it, neither at the start nor while it works.

**What goes in by itself**

* a new printing or rarity: its rarity is one the app knows, its set is out, and the sources allow it (next table);
* a new card that has at least one such printing;
* new artworks of a card, prices, and changed card texts;
* a changed name or stat, once Yugipedia says the same.

**When the sources differ.** Three voices were fetched anyway: YGOPRODeck, Yugipedia's set lists and the product list of TCGplayer
(only products with the name of the card; it writes "Common" for every short print). Nobody is asked; these fixed rules decide:

| The sources say about a code | The card database |
| --- | --- |
| two of them have the rarity | gets it |
| two know the code, agree on another rarity and lack this one | does not get it. TCGplayer counts against a rarity only if every product of the code has a known rarity |
| one has a rarity more than the other | gets it, marked with `one_source` |
| one against one | stays as it is. Where it has nothing for the code yet, Yugipedia's rarity goes in |
| "Common" against "Short Print" | keeps what it has: it is the same card, and sources differ on the word. A new code gets Yugipedia's word |
| a regional list has a rarity that the English one lacks | gets it only if the regional list is complete |
| only TCGplayer has it, or no release date is known | does not get it |

A list may know a card by another name: it is the same card if the code has one card here and the list has our name nowhere in the set.

**Several artworks under one code.** Lists say how many artworks a code has, not which pictures those are. The pictures go in by
themselves if there is only one way: the card has as many pictures as the code has artworks. The other languages take the
pictures of the English cards. Otherwise the code keeps the picture it has.

What was not taken over stands under the last update on the Updates page with its reason (`GET /updates/catalog/left-out`). It is looked at
again with every new list, so it goes in when the sources agree.

**What never happens.** No card or printing is removed or renamed, also when a source drops it. Printing ids stay, so
collections and decks keep pointing at the right card. A value you edited, a printing you deleted and a card you added
stay as you left them; the update writes the base file only, your edits are in the overlay. The result is compared with
the old view before it is written (see "Base and local edits"). If anything would be lost, nothing is written, and the job
shows why. A failed or implausible download changes nothing.

**Far more changes than usual.** Between 18 and 22 December 2026 YGOPRODeck changed 1 of 14,178 cards. If a new version
changes or drops known texts, values or printings of more than 2 % of the cards (at least 20), nothing of it is used and there is one
question (`many_changes`). New cards and sets do not count. Meanwhile the previous version stays in use.

**One source.** `one_source: "yugipedia"` (or `"ygoprodeck"`) on a printing says that only this source lists it
(`GET /api/v1/db/cards?one_source=true` lists the cards); the mark goes away when a second source lists the same. A printing that
its only source drops stays: it was on a list once.

**A new number for a card.** If a "new" card has the name and the set codes of one you have, it is the same card with another
passcode. It does not become a second card: it is a question (`renumbered`). "Accept" keeps your card with its number and
gives it the new data; "dismiss" makes two cards.

**Questions.** An update asks only these two:

| Kind | Example | Answer |
| --- | --- | --- |
| `many_changes` | a download with far more changes than usual | use it, or dismiss |
| `renumbered` | a known card under a new number | same card, or dismiss for two cards |

Questions of earlier versions (`printing`, `artwork`, `field`, `unlisted`) go away with the next update; answers that were given stay.

The page shows for each question every value that would change, as it is now and as it would be after the answer
(`Set code DS12-E002 → DS12-EN002`), and what happens to your copies. A question is asked once for all languages. An accepted answer is a local edit. A dismissed one does not come back.

**Texts that are no rarity.** Some old printings have "New", "Reprint" or a number where the rarity belongs. When a source
knows the real one, it takes their place ([repair](#repair-of-existing-entries)). Until then the row stays, without a
price. `rarities.is_junk` tells them apart. Review and scans never offer them as a choice.

**Regional codes** (`RA03-DE055`) that the card database already has are completed from Yugipedia's list for that region;
others are not added. `GET /updates/catalog/doubts` lists what is possibly incomplete: codes without a real rarity, and
regional codes where a list has more. Scanner and import should ask there (`?code=`) and not assume.

**Announced.** Printings that are not out yet, or without a code or rarity, are listed apart and are not in the card
database: they cannot be collected, scanned or valued. On the release day they join.

**History and undo.** Every update is in the history. The last 60 can be undone, always the whole run with all its languages:
what an update added goes, and the same change does not return. Two things stay and are listed in `kept` with the reason: `in use`
(a collection or deck uses the card, printing or picture, or a local edit does) and `changed since` (a later update or edit changed the
card). They do not count as undone, and the undo can be repeated once the reason is gone. An update is in the list only if
the card database was really written, also after a crash. If the list itself cannot be read, nothing is updated. Before the first
automatic update the untouched files are copied to `data/catalog/backup/`.

Every answer can be taken back by its name however old it is (older ones are in `data/catalog/answers/`), and the
copies of a correction that an answer made are kept. An answer is noted before its first write. If the app stops in the middle, half an answer is taken back and its questions
are open again. Undo takes back only what that answer changed; other corrections that were waiting are made separately.

`data/catalog/` holds the questions with your answers, the undo records, the announced printings, and in `printings/` what
each source says per code, also for regional codes (`LOB-G001`). Your answers cannot be built again: if `review.json` is
damaged, the update stops and says so.

## Correcting a code or rarity by hand

A set code or rarity changed on the page Card catalog is shown on the copies, waiting scans, review lines and purchases
of exactly that printing (by its id). Nothing in their files is rewritten, and undo of the change shows the old name
again. A copy in another language keeps its own code. The collection finds the copies under the old and the new code.

## Printings that are not released yet

A printing is unreleased if Yugipedia's lists announce it for a later day, or the day of its set is still to come. Where
no day is known, it counts as released. The automatic update and the whole download (`POST /api/v1/db/refresh`, which
says how many in `unreleased_skipped`) leave such printings out; one that is already in the card database stays. A new
card that has only such printings comes with the first one that is out.

Those already there are listed on the page **Card catalog → Changed** (`GET /api/v1/db/unreleased`), where they can be
removed (`POST /api/v1/db/unreleased/remove`), with Undo (`POST /api/v1/db/edits/{id}/undo`). One that a collection,
purchase, sale, opening, import draft or waiting scan names is never removed, nor is the last printing of a card that a
deck uses. A removed one comes back by itself on its release day.

## Repair of existing entries

Card databases, local edits and collections from earlier versions can hold wrong entries. The last step of every update
corrects them (`catalog_repair.py`, rules in `catalog_faults.py`). It does nothing if nothing changed since the last time.
**Updates → Do it by hand → Repair now** (`POST /updates/catalog/repair`) does the same at once with the lists that are here, without a download.

| By itself | Condition |
| --- | --- |
| `SP17-G037` becomes `SP17-DE037`, and other codes with wrong or lost letters | the set's list for the language of the copies is complete, no code of the set is written the old way, and exactly one code there has this card, number and rarity. Where a set has several codes per number (`DE`, `DEG`, `DES`), the rarity decides; it cannot if two of them have it, if none has it, or if the rarity itself is unclear. A lost letter of the deck (`DE012` for `DEI012`) also needs only a complete English list that has the card once |
| an owned printing gets the rarity of the list | exactly one rarity is possible, and it is certain: two sources have it, or the regional list has it and the English code has the same one. |
| "Common" becomes "Short Print", or the other way round | both YGOPRODeck and Yugipedia say so for this code or the English one in the same place of the set, and no list of theirs for these codes has the other word. A list that marks no short print anywhere in the set does not count, nor does TCGplayer. Otherwise your copies stay as they are, without a question: it is the same card, and nobody can see it on it |
| a rarity that two sources contradict goes | nothing uses it, and the code keeps a real one. Rows that you added by hand stay. If more than 200 rows of a card database were wrong, the lists are wrong, and none goes |
| "New" or "2" becomes the real rarity | the list has exactly one for this code |
| one spelling per rarity ("Starfoil" is "Starfoil Rare") | a source lists that rarity for the code |
| rows without a real rarity go, doubled printings become one | the real rarity of the code is known; nothing uses the row, also no purchase, scan or question of Review. Else it goes once nothing uses it any more. The same if the code belongs to another card. A printing that was added locally goes if a source has the same one (code, rarity and artwork) by now; the inner id that you use stays |
| an owned copy moves to another card | its set code and its stored name both belong to that one card. Purchases, orders, scans that wait and prices follow. A deck or a scan picture that names the old card by its number, or an unclear name, makes it a question |
| an owned printing that is missing in the card database is added | it is on the list |
| a link rating stored as level, "Effect Monster" for every type | the marks of an earlier import, and both sources agree on another value |
| any other local value | it came with an earlier import (the report of the [migration](#one-time-migration) lists it, and the history has no edit by hand), and both sources agree on another value |
| a local copy of an official card goes | nothing differs |

**What you entered or changed by hand** (page, API or assistant: printing, rarity, set code or a value of a card) is never changed without a
question, with one exception: no source supports it, and YGOPRODeck, Yugipedia and TCGplayer all name exactly one and the same other value
for this card and number. That is corrected, stands in the history with both values, and can be undone. **If you undo it, or enter your value again, it stays**
and is not asked again. A value of a card that you typed always stays and is no question. The history tells what was entered by hand (`catalog_by_hand.py`); imports, scans and
fills by the app are not. If the history cannot be read, nothing is corrected. The name of a card and the card a copy belongs to are not covered by the exception.

**What still is a question**, one per kind of fault, and only if your copies, purchases or scans use the printing:

* two or more real printings are possible (codes, rarities), or only one source says that yours is wrong;
* a change would lose something: two stacks that differ, a card that cannot be corrected without changing something else;
* set code and language of a copy do not match (`GAM-EN050`, German), and the set has a code for that language. Nothing is changed without your press. Copies with the same
  pattern are one question with a suggestion, one press for all, and single cards can be taken out:
  * a German copy with an English code, or one without letters: the German code, if the lists have exactly one German version of the card (`G` or `DE`);
  * an English copy with a German code: it is German, and the code stays. New copies start as English, so this counts only if nobody chose the language.

  Where the evidence is not clear (two German versions, or a language that somebody chose) the card is a question of its own without a suggestion.
  Asian prints (`A`) are never offered. **These questions are quiet:** neither Home nor Updates counts them; the card catalog has a link to them.
  An answer counts once, and only for the copies that were on the page: what is added or changed later, also while the list is open, is a new question.
  Copies that shall stay as they are can be moved to another place without being asked about again.
  Old sets with one code for all languages are not asked. A copy that a purchase or another file names is asked only for what those can follow;
* a code of an old set that no list here has (below), one question for the set;
* more than 25 corrections of owned cards in one run (`many`): printings, moves to another card, and changed names count one each, whatever the size of the collection.
  What all three sources back, and other texts and values of owned cards, count apart, with a limit of 100. What is over its limit waits for one answer.
  A wrong list is more likely than so many faults. The rest of the repair goes on.

"Keep mine" answers it for good. A printing that nobody uses is never a question. A code of another region, of the old form or of a
possible later printing, for which no list is there, stays as it is without a question.

**Versions of old sets.** Old sets were reprinted, so a card can have several real codes in one language: `PSV-G087` and `PSV-DE087`, or `PSV-087`, `PSV-E087` and
`PSV-EN087`. None of them is ever corrected to another, joined with it, or given its rarity by itself. A set counts as old if any of its codes, from any source, has
one letter or none before the number (`AST-047`), so this also holds while a list is missing. If the set has the version of your copy, only not for this card, the copy stays
as it is. If no list has that version at all and exactly one other code is possible, the copies wait as one question for the set. `G` becomes `DE` by itself only in sets that are not old.

**One card never stops the others.** Everything is tried before anything is written. A card that cannot be corrected without
losing or changing something else stays as it is in every file and becomes a question; the rest is corrected. With more than
50 such cards, even if only in one language, the correction itself must be wrong, and nothing is written in any.

**Collections.** Owned copies follow a corrected printing. Number, price, date, condition, language, edition, storage and
position stay. If the right printing is there already, both become one: stacks in the same place are joined if nothing but their number differs, else it is
a question; all others stay apart. Undo brings both printings back. The same printing under two inner ids becomes one in the same way.
Where only the inner id differs, the card database takes the id of the collection.

**Purchases and everything else that names the printing** follow (`printing_moves.py`): purchases, sales, openings and products
in the ledger change together with the collection, as one operation. Import drafts that are not saved yet, the review queue, the
scanned cards that are not cleared yet, orders of older versions, recorded prices and stated product links follow right after, also after a crash. Only the name changes, never an
amount, a date or a number of copies; a ledger that is damaged or would not add up stops the correction before anything is written.
A stated product link also follows a printing that is in no collection. After a correction to another rarity it counts for this
printing alone (`docs/Prices.md`). If nothing but such a link names the wrong printing and the right one is there already, the
wrong one goes. A Cardmarket address typed in for the wrong printing goes to the right one; if that has
another one, it keeps it, and the history names the one that is not used.
If stacks of two codes have one inner id, a record follows the stack whose code it names.
Until the next picture sync a corrected printing may show the card's other artwork.
A question remains if two different codes share one inner id that such a record uses. Undo takes everything back together. If
several collections have the printing they share its purchases, so all of them go back or none.

**Safety.** Every file is copied to `data/catalog/repairs/<id>/` and checked before it changes, the history has one entry
for the whole repair, and undo puts the files back byte for byte (after a crash in the undo, with the same content). Kept for this are only the
cards it changed, as they were, a copy of the own changes and, of each collection, the lines it changed. **The undo works until one of the corrected cards is changed**, in a collection or in a
purchase, sale or opening: then all collections stay as they are, and the answer (`kept`) names the cards. So a price or a date that
you entered after the repair is never reset. A purchase or sale of a corrected card that was entered after the repair keeps the repair too: undo that entry first. In the card database what you changed since, and cards with a printing that a collection
uses since, stay and are listed; the undo can be repeated. If another collection has the right printing under the inner id of the wrong one, it gets the right inner id too, so that all its purchases still find it. A purchase, sale or order that was removed before the repair and is brought back later gets the corrected names, and loses them again if the repair is undone after that; if its cards come back too, both keep the old name until the next repair. Nothing is guessed: an entry that was made after the repair, or whose cards were changed since, or that names several printings which the repair had joined, is not brought back after the repair was undone (409); enter it again. The list of repairs says only what really happened, also after a failed
write or a crash; a run that corrected nothing and only took over inner ids is not in it. An undone or refused
correction is not made again. After a crash or with a full disk every file is whole, old or new, and the next run does the rest,
also between `overlay.json` and the card database, which belong together.
The result does not depend on time or device, so two devices with a shared folder write the same (but for
`overlay.last-good.info.json` and the former copies `overlay.last-good-<time>.json`).

Entries in `overlay.json` that the app made carry their origin: `"origin": "repair"`, or `"origin": "scan"` with
`"confirmed": false` until a list has the printing. Your own edits have neither.

**Letters that are no region.** Codes such as `IOC-SE1` (Special Edition) are on the English lists. The app does not read `SE` or `IN` as
Spanish or Italian, and changing the language of a copy leaves such a code as it is. This holds for `S` and `I` before a letter;
`LDK2-GJ15` stays German.

## Reviewed update (Yugipedia and YGOPRODeck)

**The check** (`POST /api/v1/db/update/check`) changes nothing. It

1. downloads YGOPRODeck's card list per language into `data/catalog_update/` (the catalog files
   are not touched; 5 requests);
2. reads every TCG card from [Yugipedia](https://yugipedia.com) with Semantic MediaWiki `ask`
   queries: 500 cards per request, paged by passcode, `maxlag=5`, one request per second, the
   configurable User-Agent of the image sync (`OPENYUGI_IMAGE_SYNC_USER_AGENT`). About 30 requests
   for the whole TCG; cached in `data/catalog_update/yugipedia_cards.json` and resumed where it
   stopped. `OPENYUGI_CATALOG_UPDATE_MAX_REQUESTS` (or `max_requests`) caps the real requests of one
   check (0: cache only); **Download again** (`refresh`) fetches both sources anew;
3. compares the catalog (local edits applied) with both sources, card by card and field by field,
   and saves the report (`data/catalog_update/report.json`).

Rules (conservative):

| What | Proposed when | Value from |
|---|---|---|
| Name (per language) | Yugipedia's name for that language differs | Yugipedia |
| Attribute, Level/Rank, ATK, DEF, Link rating, Scale, type/property | Yugipedia's value differs | Yugipedia |
| Archetype | YGOPRODeck's archetype is in Yugipedia's archetype/series list; preselected only when Yugipedia lists it as an archetype (not a "(series)", a "... counterpart", a "... support", "Signature move" and the like) | YGOPRODeck (Yugipedia's list is broader: never set from it alone) |
| Card text (English) | the texts differ and Yugipedia's says the same as YGOPRODeck's (markup removed) | YGOPRODeck (keeps the formatting) |
| New card | YGOPRODeck has it and Yugipedia lists it as released in the TCG | YGOPRODeck (ids, images, printings) |
| New printing | YGOPRODeck lists a set code and rarity the card does not have; preselected only when Yugipedia's set card lists have that code with that rarity, the set is released (English release date today or earlier; Yugipedia's set page, else the app's set list) and the rarity is a known one | YGOPRODeck (image, variant id), rarity spelled as the app knows it |

* **Preselected = safe** items: both sources agree and nothing looks odd; for printings also a known
  rarity, confirmed by Yugipedia, released. `safe_only: true` takes exactly these. The report shows the
  counts: safe, needs review, not importable. The review list has a **Rarity** column (sortable, with
  a rarity filter; `GET /db/update/items?rarity=`).
* **Not importable: unknown rarity** (#638): a printing whose rarity the app does not know (`New`,
  `New artwork`, `2`, `3`, any typo the rarity mapping cannot fix) is not an item at all: it cannot be
  selected or applied (also not by id through the API, also from an older report) and is listed with
  its raw value (`GET /db/update/items?kind=not_importable`). Known spellings (`PLatinum Secret Rare`)
  are normalised, not dropped.
* **Sources disagree** (`review`): Yugipedia's value differs from YGOPRODeck's too; proposed with
  Yugipedia's value, not preselected.
* **Suspicious**: a value would be removed, a Link monster would get DEF, a Spell/Trap stats; not preselected.
* **Not proposed** (listed): YGOPRODeck changes Yugipedia does not confirm (`conflicts`), local edits
  Yugipedia disagrees with (kept; take them back under **Card catalog → Changed** if Yugipedia is right), unreleased cards.
* "None" and 0 are the same for a Link monster's DEF/Level, level-less monsters and Spell/Trap
  stats; an ATK/DEF of `?` on Yugipedia keeps the catalog's value; DEF `None → 0` that Yugipedia
  confirms for a normal monster is a real 0 (e.g. Uria).
* **Released only** (#631): a new card is proposed only when Yugipedia's TCG status says it is
  released (not "Not yet released"), with only its confirmed printings; a new printing of a set whose
  release date is still ahead (e.g. Maze of Machines) is skipped; both are listed as skipped.
* **Printings** are checked against Yugipedia's set card lists (`[[Card number::~MZMC-EN*]]`, two set
  prefixes per request, most needed first; cached in `data/catalog_update/yugipedia_printings.json`).
  A prefix not asked yet (request budget) leaves its printings "not checked", for review. A rarity the
  app does not know (`2`, `New`, `New artwork`) is not importable; a rarity that differs only in spelling
  (`PLatinum Secret Rare`) is the printing the card already has.
* When the other languages' files are much older than English (they lack printings English has), the
  report says so in one sentence; that is expected, not an error. The check takes
  `released_only: false` for an opt-in.
* Fields with a local edit are never proposed: **your edits are never overwritten**.

**Apply** (`POST /api/v1/db/update/apply`) writes the
selected items as local catalog edits in one go per language, kept in the overlay, so later updates
and refreshes keep them. Each item is checked against the catalog right before writing: a field with
a local edit made after the check, or whose value changed, is skipped as "changed since check" and
stays in the report. The history shows the apply (an overlay entry plus per-card entries with one
correlation id).

**Undo** (`POST /api/v1/db/update/undo`, default the last apply)
restores the values and overlay entries the apply changed and removes the cards and printings it
added: the catalog is as before (tested byte for byte; card files keep exactly the keys they had, e.g.
no `cardmarket_url` in de/pt files). A card changed again after the apply is left
alone and listed under `kept`. The last 50 applies are in `data/catalog_update/applied.json`, each older one in a file
under `data/catalog_update/applied/`; all can be undone. Pick `ids`, `categories` (`rename`,
`field:def`, `new_card`, ...) or nothing for every preselected item; flagged items only by id or with
`include_flagged`. The API's default is `dry_run: true`.

**Download again** (**Updates → Do it by hand → Whole card database**; `POST /api/v1/db/refresh`) is the old download that
takes YGOPRODeck's data as it is (local edits are re-applied). It is kept for repairs only. A missing
database file is still downloaded this way on first start.

Everything you change locally is also kept in **`data/db/overlay.json`**, the catalog
overlay. It is applied on top of the database on every load and after every refresh, so
local changes survive refreshes:

| Change | Where | Kept as |
|---|---|---|
| Card text and stats (name, text, archetype, ATK/DEF, level, ...) | **Card catalog → Cards**, or **Correct card** on the page of the card; `PATCH /db/cards/{id}` | field edits |
| Variant edit (set code, rarity, artwork, Cardmarket URL) | **Card catalog → Printings**; `PATCH /db/cards/{id}/variants/{variant_id}` | edit of that variant |
| Variant delete | **Card catalog → Printings → Delete printing**; `DELETE .../variants/{variant_id}` | tombstone |
| Variant add, add rarity to a set, missing variants added by hand or by a scan | **Card catalog**; `POST .../variants`; `POST /db/sets/{prefix}/rarities` | added variant |
| Name, day or picture of one set | **Set page → More**, **Card catalog → Sets**; `PATCH /db/sets/{prefix}`, `POST /db/sets/{prefix}/picture` | rule for this set (prefix and name), applied to its printings and to the list of sets; the picture is a file of its own in `data/sets/own`, the loaded one stays |
| Set prefix rename | **Card catalog → Sets**; `POST /db/sets/{prefix}/rename` | rule (also renames printings a later refresh brings with the old prefix) |
| Set delete | **Card catalog → Sets → Delete set**; `DELETE /db/sets/{prefix}` | rule |
| Custom card | **Card catalog → Add by link**; `POST /db/cards` | full card record |
| Card delete | `DELETE /db/cards/{id}` | card tombstone (a custom card is simply forgotten) |

After a refresh no printing appears twice: when a rename or edit makes two variants
identical, the one whose variant id your collections already use is kept.

Prices (`set_price`, `card_prices`) and `cardmarket_url` values written by the price tools
are not local edits; they come from their sources.

**Taking a change back.** `POST /api/v1/db/edits/{id}/undo`. The last 50 changes are in `data/catalog/edits.json`.
A change of a set (rename, delete, correction) stays listed on **Card catalog → Changed** and can be taken back however
long ago it was: it is kept in `data/catalog/set_edits.json`, which is never shortened. It is refused, and named, only if
something newer stands on it: a later change of the same set (also under its new code), of the same value or printing,
or, for a change of its name or code, an own printing of the set that was added or changed since: the message names it,
and it is removed or given up on the page of the card (**My changes**). A change that a later one covers is not taken back
before that one, so it never comes back with it. What else was changed later stays, and so does an own printing that was
removed since; its removal can then not be undone any more. For a change that an older version forgot, the way back is read from the
history; if the history does not have it, or it cannot be written down, the line says that it cannot be taken back. A
deleted own card is listed there too and comes back the same way. Own changes of single cards and printings are given up
on the page of the card at any age. A change whose way back cannot be written down (full disk, read-only folder) is not
made, and the app says so.

A backup has all these files, also those of the reviewed update, from the same moment as the own changes. A damaged one
is kept beside as `<name>.damaged-<checksum>`, the log says so, and a new one begins. A history file that cannot be read
costs only what stands in it. While a damaged file of answers is there, no copies of corrections are removed.

## Base file and view

`card_db*.json` is the **base**: what the sources say. The app shows the **view**: the base with the
overlay on top. A local edit changes the overlay and the view, never the base, also when the whole
database is saved (#643). So forgetting an edit shows the source's value at once, and an undo finds the
original value.

Versions before this wrote the view into the base. `GET /api/v1/db/overlay/baked` lists edits that are
still in there. They are harmless while the overlay holds them, and the next refresh takes them out.

Before a refresh or an automatic update is written, a guard compares the old and the new view. It refuses
the whole update, and changes nothing, if a card or printing would disappear, a printing would get another
set code, rarity or artwork, or a local edit would stop working.

## Sets

Every set has an id (`LOB~legend-of-blue-eyes-white-dragon`), because several sets can share a prefix.
`data/db/set_catalog.json` holds all of them with the source's prefix; `sets.json` is the index by prefix,
built from it, where the largest set answers for a shared prefix. Everything that takes a set code also
takes a set id, for example `GET /api/v1/db/sets/{id}`. A prefix rename in the card catalog also moves the
set's entry and survives a refresh of the set list (#589).

## File format (`schema_version: 1`)

```json
{
  "schema_version": 1,
  "updated_at": "2026-12-18T10:00:00.000Z",
  "languages": {
    "en": {
      "migrated_at": "2026-12-18T10:00:00.000Z",
      "set_rules": [
        {"op": "rename", "old": "LOB", "new": "LOB2", "at": "..."},
        {"op": "delete", "prefix": "XYZ", "at": "..."}
      ],
      "cards": {
        "46986414": {
          "fields": {"desc": "Edited text"},
          "variants": {
            "<variant_id>": {"op": "edit", "match": {"set_code": "SYE-001", "set_rarity": "Super Rare", "card_image_id": 46986414}, "data": {"set_rarity": "Ultra Rare"}},
            "<variant_id>": {"op": "delete", "match": {"set_code": "...", "set_rarity": "...", "card_image_id": 1}},
            "<variant_id>": {"op": "add", "data": {"set_code": "...", "set_rarity": "...", "set_name": "...", "card_image_id": 1}}
          }
        },
        "909942312": {"card": {"id": 909942312, "name": "Homebrew", "type": "Spell Card", "frameType": "spell", "desc": "..."}},
        "12345678": {"deleted": true}
      }
    }
  }
}
```

- Set rules apply in order, to every variant; then per-card operations. Edits and deletions
  find their variant by `variant_id`, else by `match` (the original set code, rarity and
  image, with set rules applied). Applying the overlay twice changes nothing.
- Every write holds the file's lock, is atomic, and is recorded in the history
  (`entity_type` `catalog_overlay`, plus the `card`/`catalog` entries of the database save).
- **Backups (#572)** include `data/db/overlay.json` as is. `GET /api/v1/db/overlay` returns
  the document, `PUT /api/v1/db/overlay` (admin) validates and replaces it and applies it
  to the loaded databases. Replacing the overlay does not undo edits that older versions wrote into
  `card_db.json`.

## Conflicts

A variant edit or prefix rename that would make two variants of a card the same printing
(same set code, rarity and artwork) is refused (`409` with the conflicting variants; a
note on the page), so variant ids your collections use never disappear. Edit or
delete the other variant first.

## Damaged overlay file

Every save also writes `data/db/overlay.last-good.json`, and so does the first reading of a file that came another way
(with a backup, or changed by hand), but only if nothing is missing in it that the copy has. If a save takes away or
replaces something, the former copy stays as `overlay.last-good-<time>.json` (the last five).
OpenYuGi keeps up to five versions changed outside the app separately as `overlay.last-good-<time>-external.json`.
Both histories stay on this device. Recovery looks for the newest valid copy across both histories if the current
copy is damaged. To restore a specific earlier version, inspect the file first, then use the overlay import
(`PUT /api/v1/db/overlay`). A file counts as damaged
if it cannot be read, has a wrong type or an unknown key anywhere, or is gone. If it can be read but lacks own changes
that the copy has, that is a question: OpenYuGi says how many are missing, and you choose **Use the last good copy** or
**Keep it as it is** (both with Undo). There is no question if OpenYuGi took them away itself, here or on another device:
the file has its own checksum and those of the files it follows (`written`), and the history tells it for older versions.
Both changed something offline: then the question comes. Until the file
is repaired or you have decided, nothing can be saved in it, so the copy stays, and loading uses the last good copy and the card catalog and
`GET /api/v1/db/overlay/summary` (`overlay_error`) report the problem; one entry that
cannot be applied is skipped and logged. **Updates and a refresh go on** with the good copy, because they only read the
own changes; the correction of existing entries waits. Without a good copy they are refused (history entry `catalog` /
`refresh_failed`, API `409`) until the file is fixed or restored, so local edits are never dropped silently. `PUT /api/v1/db/overlay` validates a document and
applies it to copies of the loaded databases before replacing the file.

The pages Updates and Card catalog then offer **Use the last good copy**, with its date and the number of later changes
in the history that are not in it. `overlay.last-good.info.json` has the id of the last history entry that is in the
copy; they are counted from there. The damaged file stays as `data/db/overlay.damaged-<time>.json`. Everything else that
needs the file answers `409` with the code `own_changes_damaged` until then. API (admin):
`POST /api/v1/db/overlay/last-good`, `POST /api/v1/db/overlay/last-good/keep-file` with `{lost}` (the number that you saw), and `POST /api/v1/db/overlay/last-good/undo` with its answer, as long as no own
change was made since.

A backup made meanwhile takes the good copy along (`db/overlay.missing.json`), and restoring it asks the same question
again. In every other backup there is no copy; it is made again from `overlay.json`.

## One-time migration

Databases edited before the overlay existed are migrated once per language: at the first
start of the new version (in the background), at the first refresh, or with
`POST /api/v1/db/overlay/migration` (admin). It downloads the upstream database and
compares the local file with it:

| Local difference | Becomes |
|---|---|
| Card only in the local file | custom card with its variants |
| Card text or other field differs | field edit, **marked for review** (it may be an upstream errata, not your edit) |
| Variant with a random id | added variant |
| Variant whose id belongs to an upstream printing but whose code, rarity or artwork differ (e.g. an earlier prefix rename) | variant edit |
| Upstream printing or whole card missing locally | **possible deletion**: listed in the report only, nothing is hidden |

Before writing anything it keeps a one-time copy of the database in
`data/db/pre_overlay/card_db*.json` (never overwritten) and writes
`data/db/pre_overlay/migration_report_<lang>.json` with every derived entry grouped by
kind. **Card catalog → Changed** shows what is left to look at;
`GET /api/v1/db/overlay/migration/report` (admin) returns the report and
`GET /api/v1/db/overlay/migration` the status (`pending`, `deferred`, `running`, `done`, `failed`, counts, and
`needs_review` / `review`: what is still undecided, counted against the current overlay).
To undo a kept text edit that was really an errata, use **Use upstream text** in the report
or `DELETE /api/v1/db/cards/{id}/edits` (the source's text shows again).
Add `variant_id=` to undo one variant's add, edit or deletion. Custom cards are refused
(`400`): their record is the card itself, so edit or delete the card instead.

### Possible deletions

A printing in the upstream database but missing from the old file is usually just newer
than its last download (the set list even dates announced sets in the future), so the
migration never hides one. Each row (`v:<card>:<variant>` or `c:<card>` for a whole card)
shows the set, its release date, a reason and a state: `pending`, `applied` or
`dismissed`. In the report dialog, or with
`POST /api/v1/db/overlay/migration/possible-deletions` (admin,
`{"action": "apply" | "dismiss" | "undo", "ids": [...]}`; no `ids` means every eligible row):

- **apply** hides the chosen printings (overlay tombstones, history entry);
- **dismiss** keeps them and marks them reviewed;
- **undo** puts applied ones back at once and reopens dismissed ones.

Real deletions stay listed until decided, and the pre-migration copy keeps the old file.

If the upstream database cannot be downloaded the migration is **deferred**: the copy is
kept, the status records the error, no overlay entry is written, and it retries every
15 minutes while the app runs. Running it again after it is done changes nothing.

Each language stands alone: if one fails, its status becomes `failed` with `last_error`, the
other languages still migrate, and it runs again at the next start or with the POST above.
Printings without a set code (e.g. Stainless Steel promos, `"set_code": ""`) are matched
by variant id, then by set name, rarity and artwork; coded printings keep matching by code,
rarity and artwork.

Languages migrate one after another (one upstream download in memory at a time). Each one
needs roughly 400 MB above the app's normal memory while it runs (the English, German,
French, Italian and Portuguese databases of December 2026).

**Small servers:** set `OPENYUGI_OVERLAY_MIGRATION=defer` to skip the migration at
startup. The app then works on its old `card_db*.json` as before, builds no overlay, and
the status reads `deferred` (with `deferred_by`). A refresh or
`POST /api/v1/db/overlay/migration` still runs it.

**Backups and moves (#572):** export from an instance whose migration status is `done` for
every language, or run the migration first. To move an instance that cannot migrate (for
example a small server), export with `allow_pending_migration` (API:
`GET /api/v1/backup/export?allow_pending_migration=true`; CLI: `--allow-pending-migration`).
The bundle carries the unmigrated databases unchanged, and its manifest lists each
language's status under `overlay_migration`. The instance it is restored on sees the
migration as `pending` and runs it (at startup or with the POST above). It keeps the same
edits and lists the same possible deletions as a run on the old instance.
