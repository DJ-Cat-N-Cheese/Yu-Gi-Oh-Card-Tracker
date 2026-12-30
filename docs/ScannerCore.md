# Scanner core

`src/services/scanner/core/` recognises cards. It knows nothing about pages, routes, files of the collection or threads.

```python
session = ScanSession(CoreCatalog({"en": cards, "de": german_cards}), create_reader(), "data/images",
                      net=GlyphNet.load("data/models/glyphs"))
events = session.add_frame(image, FrameMeta(capture_id="c1", rotation=90, device="k3f9", placement="7",
                                            covered=0.8))
```

`add_frame` takes about half a second and works on the calling thread: run it on a worker, never on the event loop, or use `ScanEngine` below. One session is used by one thread. Pictures of an earlier card (same `device` and `placement`) may follow later, when nothing else waits: they improve that card.

`read_picture(image)` answers for one finished picture of one card, such as an upload: an item that is named, ready or open. It leaves the card on the table alone.

## One item for each card put down

The core, not the page, makes sure that no card is doubled or lost:

* Every card put down is an item with evidence of its own. Pictures of one never change another.
* The same card again, whenever it was seen before in this scan session and also when it was saved since, may be one more copy or the same one: lifted, moved, uncovered. A picture cannot tell. It becomes an item in review with `repeats` = the other item's ID; the scan session shows that as a quiet mark on the line that is there (`ScanSession.md`). Only a certain, different printing is another card for sure. If the device saw it being laid (`began: laid`) on the same card, it counts as one more by itself.
* With two cards in view the one that is being scanned stays that until something is laid down. A name read from the other one makes no item, as long as the artwork of the first is clearly seen in front.
* Evidence never moves from one card to the next. If the name or the printed code changes although the device noticed nothing, the first such picture only makes a question and the second starts an item of its own. The one before keeps what was read of it.
* A device should never use the name of a placement twice. If it does and another card is clearly seen under it, that card gets an item of its own.
* If something was put down but looks like the card before, only nudged, the frame event says `again`: the page then offers "one more copy" for a moment (`force`). So no copy disappears without a trace.
* A person says once per such item what it is. Yes: `confirm_copy(item_id)`; nothing has to be read again. No: `forget(item_id)`. Whom an item asked about is remembered after the answer, and no item ever asks about one whose own questions lead back to it. So "the same card again" to every question always leaves one item.
* Call `forget(item_id)` after a person saved or removed an item. When they answer a question, pass `forget(item_id, card_id=chosen_id)` so the scanner compares the next picture with the name they chose. A different name with its artwork starts a new line even if the camera reported a move. The card may go on lying there; it is not reported again. With `forget(item_id, again=True)` a person takes it once more: with the next placement it is a new card, also where it lies, and it is not asked about.
* One picture with another name in the middle of a placement is `unsure`, not an entry. The next picture decides.
* A picture the reader could not read is tried again. If that fails too, the card stays open with the reason `not_read`. Send the same capture again or take another; nothing is counted twice.

## Input

| Field | Meaning |
|---|---|
| `capture_id`, `sequence` | Identity of the picture. Sent twice by the same `device`, it gets the first answer again and changes nothing. Only if no card was named in it is it read again |
| `rotation` | Clockwise degrees that make the picture upright (0, 90, 180, 270) |
| `device` | Random name the page makes up each time it loads. Without it a counter that starts again cannot be told from a late picture, and late pictures become a question instead of improving their card |
| `placement` | The device's counter. It changes when something covered the card and the picture became still again |
| `covered` | Largest share of the card area hidden since the last placement, 0 to 1, if the device knows it. Unknown counts as covered |
| `began` | What the movement before this placement was, only if the page is sure: `moved` (the same card, pushed or covered by a hand: never one more, never a question) or `laid` (one more card came, also if it looks the same) |
| `watched` | The device looked at the card without a gap since it was put down and it did not change. Whatever is read on its pictures, it is one card; another name corrects the item |
| `item` | The id the caller already gave to this card. The core uses it for the new item, if the picture starts one |
| `at` | Device clock in seconds, if known. Less than a second after its first picture it is the same card, still arriving |
| `force` | The user says: this is one more copy. Several pictures of one tap share the `capture_id` and differ in `sequence` |

## Events

| `type` | Meaning |
|---|---|
| `frame` | Always sent. `accepted`, `reason` (`blurry`, `no_card`, `unsure`, `late`, `not_read`), `more` (another picture of this card would help) and `after` (seconds to wait for it), `again` (see above), `code_area`, `light` |
| `item` | A new or changed card. The same `item.id` is updated as more is read. An item that was `ready` never changes again |

`light.problems` is what was measured: `reflection`, `dark`, `dark_edge` (lower edge of the card), `blur`, `far`. Show these. `light.advice` is a guess at what helps, not yet proven with recordings in other light: `move_lamp`, `tilt_camera`, `more_light`, `hold_still`, `closer` or empty. `light.hidden` names the printed areas nobody could read: `name`, `artwork`, `set_code`, `edition`.

An item is `ready` or `needs_review`. Reasons: `no_card`, `not_read`, `unconfirmed` (name read, but neither artwork nor code confirms it), `set_code`, `code_not_in_catalog` (see `read_code`), `edition`, `rarity`, `language` (code and text disagree, or neither says it), `artwork` (several artworks fit, or the catalogue lists another one for this code), `same_card` (all is clear except whether it is one more copy; `repeats` is set earlier). Each field has its own state: `certain`, `suggested` or `unknown`. Only `certain` fields may be saved without a person.

## How a card is decided

1. **Name.** The text reader reads the whole picture. A strong title at the top is enough to show the name; so are title and effect text that agree. Accepting the card also needs the catalogue artwork in the picture or its printed code. If neither works, a brightened copy is read once more, and a damaged title is checked against the artwork.
2. **Place.** The artwork gives the exact position of every printed line, whatever the angle.
3. **Printing.** The lower card is straightened and read again. A small network scores the codes this card can carry. The evidence of all pictures is added, with a limit, because pictures of a card lying still repeat the same error. Only what stands at the place of the code on this card counts, and one picture is one vote. A code needs two pictures in which it was read, or a clear lead with a good fit that also beats every code one digit or one set letter away: otherwise a code missing in the catalogue would be taken for its listed neighbour. Read once is enough if the artwork says which card it is, every other printing of it differs in two characters or more, and the network had a look and sees nothing clearly better. A single contradicting reading makes it a question, and so does a network that clearly sees another code than the one read twice, be it a neighbour or any other code of the card. If the effect text was read, the same code of another region is no rival.
4. **Rarity** follows from the code only if the catalogue has a single rarity for it, and for a regional code only if its English sibling has no others. `New`, `Reprint` and numbers in the catalogue are no rarities. Otherwise the item needs review with everything else filled in.
5. **First edition** is looked for at both places: at the bottom left, and on older cards under the picture on the left. It needs the word "Edition" (or its translation) at its place (in "Limited Edition" it stands much further to the right), with something before it that is at least as much like a "1st" as like the end of "Limited" (under the picture, and on cards in other languages than English and German, a clear "1st": where the word stands in a "Limited Edition" under the picture was never measured, and "Édition Limitée" begins with the word), in a picture that shows the same code, and no picture that says something else, such as "Limited Edition" or "Duel Terminal". Both the text reader and the small network look for it, and the network judges each strip at the two places by itself: beside the line there is always an empty strip. "Speed Duel" under the picture names the game and is no such line. If the catalogue knows the printing as Limited or Duel Terminal, it is a question. `first_edition.options` is `(True,)` if the line was seen but is a question all the same, for example because another picture showed an empty place: say "Looks like 1st Edition", but do not choose it beforehand. `(False,)` means that another line was read, such as "Limited Edition", and empty that nothing was seen. If one picture showed a first edition or its word and another one such a line, `proposal.first_edition` is `null`: ask. If the user chooses "1st Edition" for a whole session, that may complete only cards with `(True,)`: nothing seen is no proof, the card may have no such line.
6. **"Not a first edition" is never certain by itself.** A place that looks empty may be covered by a sleeve, or the line may be too small to read: in the first unseen pictures "looks empty" was wrong 19 times and right 12 times. So an empty place says nothing at all. The choice for the whole session or a person decides.

Catalogue rules: records with the same name are one card; every artwork is tried; a clear code the catalogue does not have is reported, never replaced.

## The picture of the user's own card

`session.picture(item_id)` (or `engine.picture`) gives the best straightened colour picture of the item: 750 x 1095 JPEG without metadata, plus `quality`, `complete` (share of the card that was in view, the rest is black), `image_id` and `capture_id`. It is `None` when the artwork could not be located.

* Ask when saving, before `forget(item_id)`. The core keeps the items of the scan session in memory and writes nothing.
* It belongs to the item, not to the card name. A corrected card keeps its picture.
* It never comes from a possible second copy: that one has an item and a picture of its own.
* For a frame kept in review, `portrait.from_frame(image, image_ids, images_dir)` straightens it once a person has said which card it is.

Storing, showing and deleting it is the server's job.

## Questions

What the core remembers between pictures (the card on the table, a doubt, the evidence) is kept per device and placement. Pictures of several devices may arrive in turns, also late ones, and also of the same card.

An item in review names everything that is not certain in `open`; `reason` is the first of it. `proposal` is what the pictures say about every field. A field nothing was read of is `null` and has to be asked: a code of which nothing was read, a rarity when several are possible, a language when neither the code nor the effect text says it, an edition line nobody could read. When it is `complete`, every field has evidence of its own and one tap can confirm the whole card; it is never saved without one. What to choose from is in the `options` of the field, the most likely first. Codes in the language that was read come first, then those whose set letters were readable, then the order of the network. Of several rarities the usual one comes first (`rarity.py`).

Readable set letters only change the order. They would settle more codes, but a code missing in the catalogue would then be taken for its neighbour.

## Own process

`ScanEngine(load_cards, images_dir, network_dir, on_status=...)` runs a session in a child process: `add_frame`, `read_picture`, `match_crop`, `picture`, `confirm_copy`, `forget`, `clear`, `catalog_changed`, `stop`. It starts with the first picture and stops after five idle minutes. All cards seen survive a stop, a crash and a hang. The picture that caused it is answered with `not_read`; `EngineError` only comes when the process does not start again. After a restart of the server call `engine.remember([Known(item_id, card_id, device, placement), ...])` once with the items of the open scan session that were not removed (`card_id` may be `None` if it is not known): the card still on the table is then a question, or nothing when `device` and `placement` are unchanged, but never a second ready card. Without a reader it raises `ReaderUnavailable`, and `status` is `unavailable` with a message for the user.

`forget` and `catalog_changed` never wait for a picture that is being read. Engine and reader share one time limit per picture (45 s). There is one text helper at a time, and it ends with its engine, whatever ends that.

* **First start:** macOS prepares its models for a new helper, which can take minutes on a busy computer and begins again if it is interrupted. So the helper is built once per version of its source (beside `network_dir`, in `text_reader`) and is not ended while it gets ready, for up to five minutes; if it refuses pictures in that time it is asked again after 20 seconds. Call `engine.prepare()` when the app starts: it returns at once and gets everything ready in the background, before the first card. `status` stays `starting` with a message; pictures of that time leave their card open, and `read_picture` and `match_crop` raise `EngineError("reader_preparing")`.
* **Outage:** after three unread pictures in a row `status` is `paused` with a message, and one picture a minute is tried. The others are answered with `not_read` at once, or `EngineError("reader_paused")`.

## When to send a picture

`follow.py` is the reference for the page. On 135 x 240 gray cells, about 15 times a second, it finds the remembered content of the card area again after shift, turn and change of size. So a moving hand-held camera does not look like a new card. `Step.new` starts a `placement`; `Step.covered` is the value for `meta.covered`. After the first card the server's outline (`located`) replaces the guide frame. `SharpestPicture` chooses which picture to send: the first one soon, later ones once the focus has settled, always the sharpest not sent yet. Before the first answer, sharpness is measured in the part of the picture where the code usually lies, in tiles, and the value counts that 7 of 10 tiles reach: a sharp artwork, an edge or a reflection says nothing about the small print. Once an answer has a `code_area`, measure the sharpness there (`sharpness(gray, area)`, `measure_again`): the artwork can be sharp while the code is not. A hand resting still on the card also starts a placement; the server finds no new card there.

**Moved, or one more laid on it?** `Step.began` says it with every new placement, if it is certain. The card before is followed forwards through the movement, and the card that lies there after it backwards. A hand that pushes or straightens a card leaves most of it in view, so one of the two is found in every picture: `moved`; the same if the card lies exactly where it lay. A card that is laid down hides the one below and is itself tilted and blurred on its way: for two pictures or more neither is found, but print can be seen that lies in no picture at rest (`foreign`): `laid`, also if it is the same card again. Not if the card that lies there is nearly where the one before lay and looks alike: something may only have been carried over it, or a second copy may lie exactly on it, and the pictures cannot tell which. Then nothing is said. Whatever is not clearly one or the other, such as a hand that covered everything or a little strange print, is not named: then the line shows that the card was seen again, nothing is joined silently. What is compared is the print, after the brightness and contrast of its surroundings are taken out, so a lamp, a shadow or the automatic exposure is no movement. The limits stand in `follow.py`; they were chosen on recordings of real scanning. `web/src/areas/scan/follow.cases.json` keeps the page and the reference the same.

## Accuracy

`src/services/scanner/accuracy.py` counts automatic accepts and later corrections in `data/scan_accuracy.json`: numbers and scan IDs only, sent nowhere. `summary()` gives the counts and the 95 % upper bound.

## Readers and models

| Reader | Where | Licence |
|---|---|---|
| Apple Vision (`text_reader.swift`) | macOS, built in | part of macOS |
| docTR | Windows and Linux; on a Mac only when asked for by name | code Apache-2.0; **licence of the weights not stated by the project** |

docTR is slower (about 3 seconds per picture on the test Mac with two threads) and needs about 3 GB of memory. Its package brings torch: 132 MB on Windows and 260 MB on Linux. `requirements.txt` takes the version without the libraries for Nvidia cards, which are about 3 GB more on Linux; the scanner reads on the processor and does not use them. For another program that needs them, delete the line `--extra-index-url` there, or install torch from the address its makers name for your card. It is loaded only when scanning starts, the first time after a download of 165 MB (`db_resnet50` and `crnn_vgg16_bn`, from their makers, compared with their full checksums before they are opened). Pictures of that time keep their card open and may be sent again. If the package is missing, `create_reader()` raises `ReaderUnavailable` with a message for the user.

**The server calls `engine.forget(id)` after an item was saved, corrected or removed.** An open item holds about 155 kB in the process and in both copies of its memory; `forget` frees it. `picture`, `forget` and `stop` never wait for a picture that is being read. `confirm_copy` waits a second at most and then returns `True`: accepted, the item comes with the events of that picture. If that is an old scan or an uploaded photo, the item goes to `ScanEngine(..., on_item=...)`, called in another thread, or without it comes with the next live picture. `stop` also ends a start that is under way.

**One tap never saves a guess.** `proposal.complete` needs a code that was never contradicted, one artwork, and an edition that was read. The code must have been read in two pictures, and the small network must not clearly see another one. After one reading the network has to prefer it to every neighbour and every other code of the card, clearly if only a weaker reader read it, or nobody. Otherwise `proposal.set_code` is `null` and `likely` names what fits best. The word "Edition" without its "1st" is asked, and so are two different lines.

**Without a complete proposal `item.likely` names at most five printings to choose from**, the best first: by the code read, then in the language of the effect text, then the artwork seen, then how usual the rarity is. Each has `variant_id`, `set_code` as the catalogue lists it, `rarity`, `image_id` and `read`. `read` is true only if this very code was read, not just its set letters or another number. If it is false everywhere, the order says little: offer all printings of the card from the catalogue. Empty for a code the catalogue lacks.

**A weaker reader proves nothing about the printing by itself.** Its lines have `proof = False`: what docTR, or the "fast" level of macOS, read of the code or the edition is a proposal. Automatic is only what the small print network alone finds certain, with the larger distance it needs without any reading. docTR's weights are those of the network, so both make the same mistakes.

**When macOS cannot read accurately.** The accurate level has to be prepared by macOS once, which takes one to two and a half minutes. Three things can go wrong, and `MacReader` handles each in the background, with a new helper for every attempt:

- *Too little disk space.* The preparation takes up to 4.7 GB for a moment, and with less than about 11.7 GB free macOS throws prepared models away again (measured on macOS 27: none of 7 starts worked with 10 to 13 GB free, all with 25 GB or more). It is therefore prepared only with 18 GB free (`SPACE_GB`; the two numbers together are 16.4). With 12 to 18 GB a preparation that passed the check before is tried once for ten seconds, below that nothing is started. The space is looked at again every 30 seconds. Nothing is ever deleted to make room.
- *A faulty preparation.* Some preparations finish and then leave out the same lines every time (2 of 7 that were checked here). So every new helper reads a drawn picture first, 22 lines of different lengths. If one is missing, the helper is not used. The preparation lies in a folder of our own (`prepared` beside the helper; `CFFIXED_USER_HOME` tells macOS, which Apple does not document), and only that folder is deleted before the next attempt. After three faulty ones in a row it rests for an hour each time.
- *A refusal or no answer.* It is tried again after growing pauses, up to ten minutes. A running helper never failed so far; it stays until the engine ends after five minutes without scanning.

The first picture waits three seconds for the accurate level, later ones not at all. Meanwhile the "fast" level names the card at once. Afterwards it changes back by itself, also for the card on the table, and the weaker readers end. Old scans that are not certain are not settled in that time.

`engine.details()["accurate"]` says it in one word: `ready`, `preparing`, `space` or `faulty`, and `None` before the start, with another reader chosen or on another system. `details()["needs_gb"]` is the space needed, `message` has the sentence for the page, and `details()["simple"]` is true while a weaker reader works. The status stays `ready`.

**A second reader in the background.** What "fast" read is never proof, so few cards become ready with it alone. Where docTR is installed, it reads the pictures of cards that are still open again: one picture at a time, at low priority and with one thread of its own so that other programs go first, one waiting picture for each card (the sharpest), three readings for each card at most. It keeps evidence of its own by the usual rules; readings of the two are never added up. The item changes only if this evidence says more, names the same card and does not contradict a code or an edition line that "fast" read. The change comes through `on_item` without another picture, or with the next picture if there is no `on_item`. Cards that were saved, corrected or removed meanwhile stay as they are. docTR takes 3 to 4.4 GB, so it is loaded only while 6 GB are available: the free, speculative and inactive pages that `vm_stat` reports. If that cannot be found out, it is not loaded. The memory is given back when the accurate level is ready or after five minutes without scanning. `read_picture` asks docTR only if it is loaded already.

**A person can choose the reader.** `ScanEngine.readers()` names those of this computer out of `accurate`, `fast` (both macOS) and `doctr`, and starts nothing. `set_reader(name)` takes effect with the next picture, `set_reader(None)` is the automatic choice and the default; another name is a `ValueError`. The cards on the table are kept. If the chosen reader does not answer, or docTR is still loading, the automatic choice reads for it and `message` says so. It is asked again after a minute, docTR as soon as it is loaded. A chosen `fast` or `doctr` on a Mac decides no more than when it helps out: `details()["simple"]` is true, and old scans that are not certain wait until the automatic reader is back.

**For the lab** `read_with_each(picture)` gives what every reader sees: `reader`, `ms`, `lines` (`text`, `confidence`) and `error` in words or `None`. It decides nothing and changes nothing in the session. Within a minute of a picture from the camera it compares nothing, because the next card would have to wait; `error` says so. It does not load docTR for it (about 3 GB), and does not start an accurate helper of its own.

The small print network is optional; without it more cards end in review. It is made on the user's computer: the first scan starts a separate low-priority process that downloads docTR's `crnn_vgg16_bn` weights from their makers, compares the full checksum before opening the file, converts them and stores the result in `network_dir`. Scanning goes on meanwhile. The converted file is compared with its checksum at every start.

**When the download fails.** docTR's address only leads on to the release page of its makers on GitHub, so that page is asked too when the address does not answer. The checksum is the same for both. If neither can be reached, `message` says so, `details()["reader_reason"]` is `download_failed`, and it is tried again every minute while somebody scans. On a Mac the "fast" level reads on meanwhile.

**Licence:** docTR's code is Apache-2.0. For these weights and the data they were trained on, the project states no licence. That is why neither the weights nor anything made from them is in this repository or its packages.

`engine.set_limits({"SLOW": 3.})` changes how often a card is looked at, for all scans until the app ends. `ScanSession.LIMITS` names what may be changed, with bounds. The limits for certainty and for "the same card" are not among them.

`engine.details()` gives the status for the page: `reader`, and `network` with `state` (`unknown`, `preparing`, `ready`, `missing`), `source` and `reason` (`not_installed`, `download_failed`, `checksum`, `failed`). After a failure it tries again after six hours or the next start of the app.

### The second look: a small language model

Optional and off at first (`second_look` in the settings of the scan session, "Second look at hard cards" on the scan page). It reads the set code and the edition of cards that the scanner knows by name but leaves open.

**What it is.** Qwen3-VL 2B (Apache 2.0) from its makers' page on Hugging Face, run by `llama-server` of llama.cpp (MIT) as its makers build it. Switching it on downloads both into `data/models/second_look`, 1.6 GB in fixed versions, compared with the SHA-256 in `local_model.py`; nothing of it is in this repository, in the builds or in a backup. A download that broke off goes on where it was. Before every start the files are compared again (about a second) and the program is unpacked anew; a file that was changed is deleted and never used. Downloading, switching and deleting need the scope `admin`. There are programs for Macs with Apple silicon (it uses the graphics chip) and for Windows and Linux on Intel and AMD processors (processor only, so slower); elsewhere the switch says that it is not available.

**How it runs.** `src/services/second_look.py` keeps the questions, `local_model.py` the files and the program. The program starts with the first question, listens on 127.0.0.1 with a port and a key of its own, has low priority, and ends after five minutes without a question, when the switch goes off, and with the app, also if that is killed. One question at a time, at most 20 seconds each. Six cards wait at most, the oldest makes room, and one card is asked about three times at most. If the program does not start or is too slow twice in a row, it rests for ten minutes and the settings say so.

**Beside the scanner.** `ScanEngine(on_question=...)` and `use_helper(True)`: with a picture that leaves a code or an edition open, the core hands out a `helper.Question` with pictures of the printed places. It is asked after 1.5 seconds, because the next pictures often settle the card; then an empty question takes it back. `take_help(answer)` gives the answer to the session as evidence, and the item that changed comes through `on_item`, as from the second reader. Cards that a person saved, corrected or removed, or that are ready, stay as they are.

**Cards that were not recognised.** If a picture names no card, although the device saw one being laid down (`FrameMeta.card`) or text was read, the question holds the whole picture, and the model reads name and set code off it. The name takes the place of the title in the usual rules (`ScanSession._take_name`), in every language of the catalogue. The card counts only with a second sign: its artwork, its text and values as the scanner read them, or a set code of this card. Otherwise, or if the code is printed on another card, it is shown as `unconfirmed` for a person to agree to. Whatever the scanner itself reads of that card later replaces such a guess. At most six pictures wait for an answer. If the same card also has a line that was read well, that one does not ask "same card again?" because of the suggestion: the suggestion is the question. Once it is answered, the app asks whether it is one more copy.

**What counts** (`core/helper.py`, `catalog.nearest`, `edition.py`). The model reads freely. A code counts if it is one of the card, apart from at most two glyphs that are often taken for each other, and every other code of the card is at least two further away. Then the same model has to pick it among similar codes, which can only refuse. "1st Edition" counts if the whole line is read in any language and picked as well; that there is none is never concluded. Neither stands against what the scanner read itself. On 168 recorded pictures this settled 12 of 37 open codes and 3 open editions, none wrong, also where the right code had been taken off the list, was painted over or was another one than listed.

### Why the older recognition is gone

Until 2026 the artwork was compared with vectors of a YOLO network (Ultralytics), and EasyOCR read the text. In a comparison on 53 cards from camera recordings, in colour, the network's first choice was right for 1 card with the old crop and for 6 with a perfect one; plain gradient directions were right for 41 with that perfect crop. The network did find 20 of 21 catalog pictures among all of them, so it works, but not on camera pictures.

## Old saved scans

`engine.match_crop(picture, card_id, owned)` finds the exact printing of one finished card picture. Only printings of that card are candidates, and the rules for "certain" are those of a live scan. Cards the user owns come first among the suggestions; owning a printing never makes it certain. A picture that shows another card than its file name says gives `other_card` and is not assigned. A missing first edition line is never proven, so scans without a readable one stay open.

`src/services/scanner/old_scans.py` is the job around it: one picture per step, stoppable, safe to repeat, and it never changes a file. The server supplies the store that keeps assignments and writes the history. A picture the reader did not answer has no result: it is tried again, and if the outage lasts the job ends and a later start goes on there. While only the weaker reader of a Mac works, the job ends before the first scan it cannot settle. Raise `MATCHER_VERSION` when recognition improves: open scans are then tried again, settled ones are not.
