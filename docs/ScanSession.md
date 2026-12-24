# Scan session and Review (web app)

Server side of the pages Scan and Review. How to use them is in `CardScanning.md`, how the scanner decides in `ScannerCore.md`.

**The rule:** a wrong card is never saved silently, and a scanned one is never lost or counted twice. A question is better.

| Module | Does |
|---|---|
| `src/services/scan_core.py` | The only place that knows the scanner core. The core decides what a picture shows and whether it is a new card |
| `src/services/scan_session.py` | Pictures, cards, settings, undo. One file `data/scans/session.json`, pictures in `data/scan_frames/` (private, not in a backup) |
| `src/services/scan_printings.py` | The printings an unclear card can be |
| `src/services/review_desk.py` | Questions and answers. A question is a card of the session in the state `needs_review` |
| `src/services/scan_saving.py` | Saving through `operations`: collection, list and undo as one step. The scans of the cards go to `card_scans` afterwards |
| `src/services/scanning.py` | The instances of this installation |

## Life of a card
`reading` (better pictures may follow) -> `ready` or `needs_review` -> `ready` (answered) -> `saved`, or `removed`.

- A card is `ready` only if card, set code, rarity, artwork, language and edition are all certain. One exception, as in the scanner core: a set code without a region counts as English if the text does not say otherwise; the language is then in `derived`, so a page shows it as concluded, not as read. The default language is only shown first in a question. Rarity and edition have no default and are never preselected.
- The owner can say `same_for_all`: "1st Edition" or a language for all cards of this list. It is off at the start, a chip on the page, and off again when the list is saved or cleared. It fills only what the scanner could not read. If the picture shows something else, the card becomes a question.
- The edition is one question for the whole session. `counts.asks_edition` says how many waiting cards it is about, `same_for_all.first_edition` is the answer. "Unlimited" completes every card on which nothing says 1st Edition. "1st Edition" completes a card only if a part of it could be read (`looks_first`), or if it was read without certainty. If the picture shows nothing about the edition, the answer comes first in the card's question (`suggested.first_edition`) and one press confirms the card: a pile may be mixed, and nobody would notice the wrong one. What is completed is one step that can be undone. Cards of an import are left alone.
- `same_for_all.mixed_editions` is the third answer: the pile is mixed, every card is asked about on its own. It lasts as long as the list. An answer in Review can say the edition for all in the same request (`edition_for_all`), which is one step.
- `for_all` of a card names the parts it got from such an answer. If the answer changes later, the page shows how many cards keep the earlier one; they are changed only if a person says so.
- Its `id` stays the same all the way and is the `source_ref` for the ledger. Each physical card has its own.
- What a person changed, answered or removed is not changed by later pictures.
- `likely` are the printings the scanner thinks possible, best first. It is an order only: nothing of it is chosen, and `read: false` means that nothing on the card speaks for it. `proposal` is a whole answer (set code, rarity, artwork, language, edition). It is kept only if it is complete, exists in the catalog and says nothing else than what is certain or was said by a person. Then `suggested.complete` is true and one press confirms the card. In every other case nothing is preselected.
- "One more copy" (`possible_copy`) says only that the card counts: `POST /review/batch` with `one_more_copy`. It is one step for Undo. What is open about the card is asked next. The scanner core is told (`confirm_copy`), and may send the same card again with what it can read now; that fills the same card (`on_item`), never a new one, and never one that was changed, saved or removed meanwhile. Undo of "one more copy" asks again whether the card counts, whatever the scanner answered in between; what it read stays.
- No card counts twice (`_ask_doubled`, for every change, whoever makes it). A line that becomes `ready` beside one that counts already, with the same set code and rarity, is asked `possible_copy` instead, unless the page saw it being laid down on the card before (`began: laid`, kept as `laid_clearly`). Within a second nobody lays down two. Other cards between them, or another printing, are never asked about; a line without a name between them is no other card. Only a "yes" saves it.
- `PATCH /scan/items/{id}` takes a `printing_id`, or any `set_code` with its `rarity`. If the catalog lacks it, the answer is `422 printing_unknown` until `not_in_catalog` says that it exists. A card that is saved already can only become a printing of the catalog (`409 saved_already`).
- An answer has to say every part in `open`; otherwise `422 <part>_needed`. If the language is open, the region in the code says it, and it then stands in `derived`. `422 language_needed` if the code has no region or the text looked like another language; `current.code_language` is the one to offer first.
- A set code only chooses the printing, never the language, however it comes: chosen from a list (`choice_id`, `printing_id`) or typed (`set_code`, also with `not_in_catalog`). The catalog names nearly every printing by its English code. A language that is known stays, like edition, condition and place, and the code is written in it: `LOB-EN001` for a German card is stored as `LOB-DE001`. Only `language` in the same request changes it, and the code with it. `422 language_needed` if the catalog has the printing without letters only (`SDK-001`, English) and the card is in another language. A typed code without letters that the catalog does not list itself means its sister there, if it has one: `DS11-012` is DS11-EN012, stored as `DS11-DE012` for a German card, and nothing new for the catalog (`Printings.lettered`). It says no language: `422 language_needed` if that of the card is not certain. Without a sister it is `422 printing_unknown` until `not_in_catalog`. With `not_in_catalog` the code is taken as it is written, for an old card really printed without letters. Other letters that the catalog lacks (`LOB-FR001`) mean its sister too, and only `not_in_catalog` adds that printing to the catalog. One place decides the language: `ReviewDesk._kept`. The pages say "Language stays German" under a typed code with other letters, with one press to change it. Pages show the codes the same way (`onCard`).
- A set code and a language that exclude each other are never taken: `422 contradiction` for an answer or a correction, a question about the language if the scanner, "the same for all" or the older page says so. The rule is `contradiction()` of `card_scans`.
- Every change names the `revision` of each card as it was shown. If a picture changed one meanwhile, nothing is done: `409 item_changed`.
- A set code typed by hand is stored as it is printed: `ds99 en007` is `DS99-EN007`. What cannot be a set code is refused (`422 set_code_unclear`), for the collection and for the catalog.
- A printing that a person chose and the catalog lacks (`new_printing`) is added to the catalog after saving, with `origin: scan, confirmed: false` in the overlay.

## One line for each card
A card that was in the picture has a line, and it stays until a person removes it, saves it or it turns out to be the card before.

- The page sends `card: true` with a picture in which something printed can be seen (`printed()` in `web/src/areas/scan/follow.ts`; a hand or an empty table is smooth). `submit` then makes the entry at once: state `reading`, with the picture, in the order of laying down (`order`), also while others wait to be read. The answer names it (`item_id`). Until the server has the picture, the page itself shows the line (`laying.ts`) under the same key, so nothing jumps.
- The page sends a picture only after the next look shows the same card (`settleFresh` in `capture.ts`): between a look and its picture the card may have been changed. Only if a card has no other picture does it go all the same: the card gets its line, and two equal ones are asked about.
- More pictures of the same placement fill the same entry. If nothing could be read on any of them, it stays as `needs_review` with the question `card`. Only a picture without `card` can end without an entry.
- If the scanner says later that it was the card before, the entry joins that one: `item.removed` with `into`, and the page lights up the other line. This happens only as long as nobody decided about it.
- `fits` is the one printing that goes with everything that was read. The page shows it as a question ("BLGG-EN136, Ultra Rare?") with one press for yes, which is an ordinary answer. It is never taken by itself.
- A reading may come much later than the picture, also from another worker (`on_item`). It completes the entry and never changes what a person decided. `person_revision` is the last revision a person made: an answer given to an older revision is taken if only readings came since.
- The list is newest first. Beside the camera it scrolls by itself, on a phone with the page. Whoever has scrolled down keeps the line they look at.
- `stack_mode` of older clients is accepted and does nothing.

**Moved or one more?** The page follows the card in every picture and says with a new placement what the movement before it was (`began`): `moved` is the same card, `laid` is one more, also if it is the same one again. If it is not sure it says nothing, and only then is asked "Same card again, or one more?". Without any movement (`watched`) it is always one card, whatever is read on it. How this is told apart: `ScannerCore.md`. If no picture of a card was good enough before a hand moved it, its line "Not recognized" stays beside the right one: nothing proves that they are one card, and a lost card would be worse. "Take it again" (`take_again`) removes the line and tells the scanner, so the card that still lies there gets a new one.

## Undo
`undo_id` in an answer is the step just made, or null if nothing changed. A step can be undone, in any order, as long as no later step touched the same cards and they are not saved. A card that an answer sent into an opened product is the exception: undoing the answer takes it out of the collection, its pack and the ledger (`take_out`), and the question stands again. If one of the cards cannot be taken out, because it was sold or cannot be told from others any more, nothing is changed. Answered again, such a card asks for its product, because it was taken out before. What a later picture found out about a card stays when an earlier change is undone. The last 50 scanned cards and, apart from them, the last 50 other steps are kept. Undoing an answer or a copy takes the extra copies out of the session.

Undo belongs to the device. A page names itself with `X-Device-Id`; `GET /scan/session` then lists only the steps of this device (`undo`), and a scanned card belongs to the device whose camera saw it. A save is a step like the others and carries `operation_id`: it is undone through its operation. So Undo and Z take back the last thing done here, never something another device did.

## Pictures that are not sent yet
Each card that is laid down puts its sharpest picture into the outbox of the page (`web/src/areas/scan/outbox.ts`), also when the next card comes first. It is sent again until the server has it, in order, with the same `capture_id`, so nothing is counted twice. With 20 pictures waiting the page takes no more and says "Wait"; that is the only time. In every other case it says "Got it, next card" as soon as there is a picture of the card. A card that gave no usable picture is said. The outbox lives as long as the page is open: before a reload the browser asks, after it the pictures are gone.

## If the session file cannot be read
It is put aside as `session.json.damaged-*`. No picture is deleted: those not read yet wait as `unread`, the others stay in the folder. Cards of the older pages are not taken over again by themselves (`asks_about_older`, `POST /scan/session/older`); which ones were is also kept in `taken_over.json`.

## Life of a picture
Accepted = written to disk. It is deleted only after its result is stored, and once it was discarded and the undo step is gone. If reading fails it is tried again after newer pictures, at most three times, then it is `unread`: try again, ask in Review, or discard. A waiting picture can be discarded too, except the one being read (`409 being_read`). While the scanner does not work, pictures wait. After a restart they are read, and the scanner core is told which cards it had seen and which one lay there last (`remember`), so that it is not counted again. A card is read until another one is named, nothing lies there or five seconds passed without a useful picture; a blurry one ends nothing. `settings.reading_paused` lets pictures be taken but not read; those that wait can be looked at and discarded, except the one being read.

A picture shows one physical card. If an answer says "3 copies", one of the three has it, and "one more copy" has none.

The pictures of a card are deleted when it has left the session and no undo step needs it. Of saved cards taken off the list, the last 300 straightened pictures stay, for an undone save.

## Saving
Where cards go has one answer, `preferences.where_cards_go()`: the collection chosen for them (`settings.collection`), otherwise the open one. With several collections and no choice there is none: the page asks. The first card keeps the open one in `settings.collection` until nothing waits any more, so opening another collection moves no cards. The session gives it as `target`; filing into an opened product, saving and new imports use the same. The choice follows a rename, a merge and the Undo of that merge, under the lock of the session (`persistence.moving_files`), and a save that waited for it goes there too. If the merge gave their storage another name, the waiting cards and the storage chosen for new ones follow that as well. If it was deleted, `target.gone` names it, cards for an opened product wait, and the page asks.

If a storage of that collection gets a new name, also by Undo, the settings and the waiting cards follow (`rename_storages`). If it was deleted and its cards were moved to another one, they follow there, and with Undo exactly those come back (`scanning.storage_deleted`). After a deletion without moving they keep its name and wait: the page asks for another storage, saving answers `409 storage_missing`, and no card is put into an opened product before that.

`POST /scan/session/commit` needs `src/services/operations.py`; without it the answer is `503 saving_not_ready` and the cards stay. `503 operation_pending`: the save finishes by itself, its cards are locked (`being_saved`) until then. The request names the cards that were shown, each with its `revision`; exactly these are saved, or none (`409 session_changed`).

The scans follow afterwards, stored by the worker: `pictures_due` and `pictures_missing` in the counts. No card leaves the session before its picture is stored, also after a crash. A picture that could not be stored stays due and is tried again after 5 seconds, then after twice as long each time, at most 15 minutes, and at once after a restart. Only one that is gone or is no picture is given up; `picture_problem` says so.

If the save is undone, its scans are hidden (`card_scans.hide`), not put into the bin. If the card is saved again, the same scan is shown again, with the printing and the copy it has now (`scan_of`). It needs no file for that.

A card that was moved before its picture was stored is followed if only one stack can be it. Otherwise the scan stays with the printing without a link, and `picture_note` and `pictures_unlinked` say so.

With `keep_camera_pictures` whole camera pictures go to `data/scans/raw_images`, which is part of the backup.

The undo of a save goes through the operation and brings the cards back to the list, with what was said for all of them. If two devices save the same cards, the slower one gets `409 already_saved` and nothing is saved twice.

## Order of reading
One picture at a time. Every card that was put down is read once, in their order, before any is read a second time; then more pictures of the card that lies there now, and those of earlier cards last. So a slow computer still has an entry for each card soon, and only its open questions wait. The page sends up to four pictures of a card without waiting for an answer, because the hand is often gone only after the first one. As soon as the card is clear, those of it that still wait are left out (`capture.done` comes for them too), except a picture that somebody asked for with the button.

## Events (`/api/v1/live`)
Topic `scan`: `session.changed`, `capture.queued`, `capture.done`, `capture.failed`, `item.changed`, `item.removed`, `engine.changed`, `camera.changed`. Topic `review`: `review.changed` with `pending` (`skipped` is always 0). Events carry ids and counts, never pictures. `item.removed` has `into` if the entry joined another one. `lamp` of `capture.done` says that a lamp mirrors on the card and its edition is still open: the camera page asks to move the lamp, until the white is gone from its live picture; then it sends one more picture of the same card, at most three times. The hint also goes when no card lies there any more, or when somebody answers the edition of that card. It cannot know whether there is a line to be read: an Unlimited card gets it, too.

## Clear and Delete all
"Clear" (`DELETE /scan/session`) takes the finished cards off the list and leaves the open questions. "Delete all" (`?everything=true`) takes every line: open questions, cards still being read, and the pictures that wait. Saved cards stay in the collection, and cards that are being saved at that moment stay in the list. It is one undo step, and that brings back the lines, their pictures and the pictures nobody had read. A picture that was being read at that moment and a later one of the same placement bring nothing back; the same card laid down once more is a new card, also after a restart. A picture that a page has not sent yet is unknown to the server, so its card still comes in.

## Cards of a product that is being opened
While a sealed product is being opened, a clear card that fits is saved by itself into its pack (`src/services/scan_filing.py`; rules in `Ledger.md`). It stays in the list with `state: "saved"`, `filed` and `product`; `GET /scan/items` shows it only with `filed=true`. If two products fit, the card becomes a question (`question: "product"`) and nothing is saved before the answer: `POST /scan/items/product`. The same call moves cards that are saved already, to another pack, another product, or none. `POST /scan/items/{id}/take-out` takes a card that was scanned twice out of the collection too. A product opened after a card was scanned is never proposed for that card; the page can still name it.

A window of the page works with what was there when it opened (`useAsOpened` in `web/src/data/openings.ts`). Otherwise a press repeated after a lost answer would be another request, and a second copy would be opened.
