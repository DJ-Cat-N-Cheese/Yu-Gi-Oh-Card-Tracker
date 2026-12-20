"""Last-resort title evidence from the original upright camera frame."""
from src.core.utils import normalize_card_name


def _rows(raw, engine, width, height, full_height, *, tilted=False):
    # Both engines can split the title into several boxes. Join spatial peers,
    # never search substrings of an effect or concatenate unrelated lines.
    if engine == "doctr":
        boxes = (([(x * width, y * height) for x, y in word.geometry], word.value, word.confidence)
                 for page in raw.pages for block in page.blocks
                 for line in block.lines for word in line.words)
    else:
        boxes = raw
    words = []
    for box, text, confidence in boxes:
        xs, ys = zip(*box)
        center = (max(ys) + min(ys)) / 2
        if center < full_height * .37:
            words.append((center, min(xs), max(xs), max(ys) - min(ys), text.strip(), confidence))

    rows = []
    for word in sorted(words):
        # A long title can slant by more than one letter height across a
        # handheld image. Follow small successive offsets, with a total cap.
        first = rows[-1][0] if rows else word
        tolerance = .55 * max(word[3], first[3])
        if (not rows or word[0] - first[0] > tolerance * (2 if tilted else 1)
                or word[0] - rows[-1][-1][0] > tolerance):
            rows.append([])
        rows[-1].append(word)
    for row in rows:
        row.sort(key=lambda word: word[1])
        if (row[-1][2] - row[0][1] < .16 * width
                or max(word[3] for word in row) < .015 * full_height):
            continue
        # Always consider the full row. An attribute icon may also produce
        # one tiny token on the right. Reject competing identities below.
        names = {normalize_card_name(" ".join(word[4] for word in row))}
        _, left, right, _, token, confidence = row[-1]
        if (len(row) > 1 and left > .70 * width and right - left < .10 * width
                and ((len(token) <= 3 and token[:1] in ("(", "[", "{"))
                     or (len(token) <= 2 and confidence < .5))):
            names.add(normalize_card_name(" ".join(word[4] for word in row[:-1])))
        # Short names need a complete, prominent line with reliable word
        # boundaries. Do not trim an icon or punctuation to manufacture one.
        tokens = tuple(token.casefold() for word in row for token in word[4].split())
        short_words = ()
        if (len(tokens) >= 2 and all(token.isalpha() for token in tokens)
                and all(word[3] >= .025 * full_height and word[5] >= .60 for word in row)):
            short_words = tokens
        yield names, short_words


def read_title(scanner, frame, engine, catalog):
    """Return one distinctive whole-row match, rejecting colliding catalog IDs."""
    if not catalog or engine not in ("easyocr", "doctr"):
        return None
    h, w = frame.shape[:2]
    for crop in (frame[:int(h * .37)], frame):
        _, _, raw = scanner._run_ocr_on_crop(crop, engine)
        rows = list(_rows(raw, engine, w, len(crop), h))
        if not rows:
            return None
        names = {name for row, _ in rows for name in row if len(name) >= 8}
        if not names:
            return None
        matches = {card.id: card for cards in catalog.values() for card in cards
                   if normalize_card_name(card.name) in names}
        if matches:
            if len(matches) != 1:
                return None
            card = next(iter(matches.values()))
            # The first prominent row must itself be the title. Never recover
            # a card mentioned by name farther down a block of rules text.
            first_names, short_words = rows[0]
            key = normalize_card_name(card.name)
            if key not in first_names:
                return None
            if len(key) < 10 and tuple(card.name.casefold().split()) != short_words:
                return None
            return {"card_id": card.id, "name": card.name}
        # EasyOCR may segment the band differently with full-frame context.
        if engine != "easyocr":
            break
    return None
