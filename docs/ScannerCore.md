# Scanner core

`src/services/scanner/core/` recognises cards. It knows nothing about pages, routes, files of the collection or threads.

```python
session = ScanSession(CoreCatalog({"en": cards, "de": german_cards}), create_reader(), "data/images",
                      net=GlyphNet.load("data/models/glyphs"))
events = session.add_frame(image, FrameMeta(capture_id="c1", rotation=90, placement="7", covered=0.8))
```

`add_frame` takes about half a second and works on the calling thread: run it on a worker, never on the event loop. One session is used by one thread. Pictures of an earlier card (same `placement`) may follow later, when nothing else waits: they improve that card. Call `forget(item_id)` once a person has saved, corrected or removed an item.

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

## Readers and models

| Reader | Where | Licence |
|---|---|---|
| Apple Vision (`text_reader.swift`) | macOS, built in | part of macOS |
| docTR | elsewhere, `python-doctr[torch]` | Apache-2.0 |

Without a reader `create_reader()` raises `ReaderUnavailable` with a message for the user.

The small network is docTR's `crnn_vgg16_bn`. Its weights are not in this repository. `small_print.prepare(folder)` converts the ones docTR downloads itself; run it in a separate process, because it needs torch. The result is checked by checksum on every start. Without the network, scanning works, and more cards end in review.
