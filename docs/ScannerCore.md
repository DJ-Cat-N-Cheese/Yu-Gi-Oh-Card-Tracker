# Scanner core

`src/services/scanner/core/` recognises cards. It knows nothing about pages, routes, files of the collection or threads.

```python
session = ScanSession(CoreCatalog({"en": cards, "de": german_cards}), create_reader(), "data/images",
                      net=GlyphNet.load("data/models/glyphs"))
events = session.add_frame(image, FrameMeta(capture_id="c1", rotation=90, placement="7", covered=0.8))
```

`add_frame` takes about half a second and works on the calling thread: run it on a worker, never on the event loop, or use `ScanEngine` below. One session is used by one thread. Pictures of an earlier card (same `placement`) may follow later, when nothing else waits: they improve that card. Call `forget(item_id)` once a person has saved, corrected or removed an item.

## Input

| Field | Meaning |
|---|---|
| `capture_id`, `sequence` | Identity of the picture. Sent twice, it gets the first answer again and changes nothing |
| `rotation` | Clockwise degrees that make the picture upright (0, 90, 180, 270) |
| `placement` | The device's counter. It changes when something covered the card and the picture became still again |
| `covered` | Largest share of the card area hidden since the last placement, 0 to 1, if the device knows it |
| `at` | Device clock in seconds, if known. A picture without a name less than a second before the next placement was the same card arriving |
| `force` | The user says: this is one more copy |

## Events

| `type` | Meaning |
|---|---|
| `frame` | Always sent. `accepted`, `reason` (`blurry`, `no_card`, `same_card`, `late`), `more` (another picture of this card would help) and `after` (seconds to wait for it), `light` |
| `item` | A new or changed card. The same `item.id` is updated as more is read. An item that was `ready` never changes again |
| `copy_question` | The card of `item_id` was moved, or a second copy lies on it. A picture cannot tell. `reason` is `moved` or `same_place`. Nothing is added; it may be sent again, so show one question per item |

`light.problems` is what was measured: `reflection`, `dark`, `dark_edge` (lower edge of the card), `blur`, `far`. Show these. `light.advice` is a guess at what helps, not yet proven with recordings in other light: `move_lamp`, `tilt_camera`, `more_light`, `hold_still`, `closer` or empty. `light.hidden` names the printed areas nobody could read: `name`, `artwork`, `set_code`, `edition`.

An item is `ready` or `needs_review`. Reasons: `no_card`, `unconfirmed` (name read, but neither artwork nor code confirms it), `set_code`, `code_not_in_catalog` (see `read_code`), `edition`, `rarity`, `language` (code and text disagree, or neither says it), `artwork` (several artworks fit, or the catalogue lists another one for this code). Each field has its own state: `certain`, `suggested` or `unknown`. Only `certain` fields may be saved without a person.

## How a card is decided

1. **Name.** The text reader reads the whole picture. A strong title at the top is enough to show the name; so are title and effect text that agree. Accepting the card also needs the catalogue artwork in the picture or its printed code. If neither works, a brightened copy is read once more, and a damaged title is checked against the artwork.
2. **Place.** The artwork gives the exact position of every printed line, whatever the angle.
3. **Printing.** The lower card is straightened and read again. A small network scores the codes this card can carry. The evidence of all pictures is added, with a limit, because pictures of a card lying still repeat the same error. A code needs two independent readings or a clear lead with a good fit; contradicting readings are a question.
4. **Rarity** follows from the code only if the catalogue has a single rarity for it. Otherwise the item needs review with everything else filled in.
5. **No edition line** is believed only when the smaller number beside it was readable twice.

Catalogue rules: records with the same name are one card; every artwork is tried; a clear code the catalogue does not have is reported, never replaced.

## The picture of the user's own card

`session.picture(item_id)` (or `engine.picture`) gives the best straightened colour picture of the item: 750 x 1095 JPEG without metadata, plus `quality`, `complete` (share of the card that was in view, the rest is black), `image_id` and `capture_id`. It is `None` when the artwork could not be located.

* Ask when saving, before `forget(item_id)`. The core keeps the last 12 items in memory and writes nothing.
* It belongs to the item, not to the card name. A corrected card keeps its picture.
* After a `copy_question` it no longer changes, because another copy may lie there.
* For a frame kept in review, `portrait.from_frame(image, image_ids, images_dir)` straightens it once a person has said which card it is.

Storing, showing and deleting it is the server's job.

## Own process

`ScanEngine(load_cards, images_dir, network_dir, on_status=...)` runs a session in a child process: `add_frame`, `picture`, `forget`, `clear`, `catalog_changed`, `stop`. It starts with the first picture and stops after five idle minutes; the card on the table survives that. A crash or a hang costs one picture (`EngineError`). Without a reader it raises `ReaderUnavailable`, and `status` is `unavailable` with a message for the user.

## When to send a picture

`follow.py` is the reference for the page. On 135 x 240 gray cells, about 15 times a second, it finds the remembered content of the card area again after shift, turn and change of size. So a moving hand-held camera does not look like a new card. `Step.new` starts a `placement`; `Step.covered` is the value for `meta.covered`. After the first card the server's outline (`located`) replaces the guide frame. `SharpestPicture` chooses which picture to send: the first one soon, later ones once the focus has settled, always the sharpest not sent yet. A hand resting still on the card also starts a placement; the server finds no new card there.

## Accuracy

`src/services/scanner/accuracy.py` counts automatic accepts and later corrections in `data/scan_accuracy.json`: numbers and scan IDs only, sent nowhere. `summary()` gives the counts and the 95 % upper bound.

## Readers and models

| Reader | Where | Licence |
|---|---|---|
| Apple Vision (`text_reader.swift`) | macOS, built in | part of macOS |
| docTR | only when asked for by name | code Apache-2.0; **licence of the weights not stated by the project** |

docTR is therefore never started by itself, and Linux and Windows report a missing reader for now. `create_reader()` then raises `ReaderUnavailable` with a message for the user.

The small print network is optional; without it more cards end in review. It is made on the user's computer: the first scan starts a separate low-priority process that downloads docTR's `crnn_vgg16_bn` weights from their makers, compares the full checksum before opening the file, converts them and stores the result in `network_dir`. Scanning goes on meanwhile. The converted file is compared with its checksum at every start.

**Licence:** docTR's code is Apache-2.0. For these weights and the data they were trained on, the project states no licence. That is why neither the weights nor anything made from them is in this repository or its packages.

`engine.details()` gives the status for the page: `reader`, and `network` with `state` (`unknown`, `preparing`, `ready`, `missing`), `source` and `reason` (`not_installed`, `download_failed`, `checksum`, `failed`). After a failure it tries again after six hours or the next start of the app.

## Old saved scans

`engine.match_crop(picture, card_id, owned)` finds the exact printing of one finished card picture. Only printings of that card are candidates, and the rules for "certain" are those of a live scan. Cards the user owns come first among the suggestions; owning a printing never makes it certain. A picture that shows another card than its file name says gives `other_card` and is not assigned. One picture cannot prove that the first edition line is missing, so such scans stay open.

`src/services/scanner/old_scans.py` is the job around it: one picture per step, stoppable, safe to repeat, and it never changes a file. The server supplies the store that keeps assignments and writes the history. Raise `MATCHER_VERSION` when recognition improves: open scans are then tried again, settled ones are not.
