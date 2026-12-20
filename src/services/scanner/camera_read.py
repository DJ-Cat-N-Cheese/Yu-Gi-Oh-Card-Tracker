"""Small-print recovery from upright camera images, before contour selection."""
import re

from src.services.scanner.hybrid import CODE

from src.services.scanner.title_review import _rows


def read(scanner, frame, catalog):
    """Read the top heading and magnify contrast where the artwork meets the text.

    The crop is deliberately larger than a rectified ROI. It handles a tilted
    card, with or without a sleeve, and does not depend on a successful warp.
    """
    import cv2

    h, w = frame.shape[:2]
    band = frame[:int(h * .36)]
    _, _, raw = scanner._run_ocr_on_crop(band, "doctr")
    rows = list(_rows(raw, "doctr", w, len(band), h, tilted=True))
    names = {key for row, _ in rows for key in row if len(key) >= 8 and key in catalog.names}
    title = ""
    if rows and len(names) <= 1:
        first, words = rows[0]
        if names & first:
            key = next(iter(names))
            ids = catalog.names[key]
            if len(ids) == 1:
                name = catalog.cards[next(iter(ids))]
                if len(key) >= 10 or tuple(name.casefold().split()) == words:
                    title = key
        elif not names:
            title = min(first, key=lambda x: (len(x), x))
            if len(title) < 10:
                title = ""

    # A portrait card filling the height of a landscape photograph places
    # the code near the lower centre, occasionally below the live camera ROI.
    if w > h:
        patch = frame[int(h * .56):int(h * .84), int(w * .44):int(w * .78)]
    else:
        patch = frame[int(h * .47):int(h * .76), int(w * .39):int(w * .98)]
    gray = cv2.cvtColor(patch, cv2.COLOR_BGR2GRAY)
    sharp = cv2.addWeighted(gray, 2.4, cv2.GaussianBlur(gray, (0, 0), 2), -1.4, 0)
    contrast = cv2.createCLAHE(clipLimit=3.).apply(sharp)
    texts, scores, _ = scanner._run_ocr_on_crop(cv2.cvtColor(contrast, cv2.COLOR_GRAY2BGR), "doctr")
    codes = {word.upper(): confidence for word, confidence in zip(texts, scores)
             if CODE.fullmatch(word.upper())}
    # Keep incomplete printed tokens apart from exact codes. They can
    # shortlist art for manual review but cannot vote on the printing.
    fragments = {word.upper() for word, score in zip(texts, scores)
                 if score >= .5 and re.fullmatch(r"[A-Z0-9]{2,6}-(?:EN|DE)[A-Z0-9]{3}", word.upper())}
    return [[title], sorted(codes or fragments)], codes


def independent(frame, previous):
    """The same sample, including a uniform exposure offset, is not a second capture."""
    import cv2
    import numpy as np

    def thumbnail(image):
        gray = cv2.cvtColor(image, cv2.COLOR_BGR2GRAY)
        return cv2.resize(gray, (128, 128), interpolation=cv2.INTER_AREA).astype("float32")

    # Chroma subsampling alone can produce visible differences between
    # a 1080p JPEG and a lower-quality 720p encoding of the same pixels.
    a, b = thumbnail(frame), thumbnail(previous)
    if min(a.std(), b.std()) < 1:
        return False
    return np.std(a - b * (a.std() / b.std())) > .75


def aligned_identity(frame, images_dir, catalog, heading, code):
    """Use one ambiguous prefix glyph to find *artwork*, never to repair a code."""
    from difflib import SequenceMatcher
    from pathlib import Path

    import cv2
    import numpy as np

    from src.core.utils import normalize_card_name
    from src.services.scanner.finish_evidence import _align

    if not heading or code in catalog.prints or not CODE.fullmatch(code):
        return None
    prefix, number = code.split("-")
    glyphs = dict(zip("0O1I5S", "O0I1S5"))
    candidates = set()
    for pos, char in enumerate(prefix):
        if char in glyphs:
            key = prefix[:pos] + glyphs[char] + prefix[pos + 1:] + "-" + number
            candidates.update((cid, image) for cid, _, image, _ in catalog.prints.get(key, ()))
    if len(candidates) != 1:
        return None
    cid, image = candidates.pop()
    if not isinstance(image, int):
        return None
    title = normalize_card_name(catalog.cards[cid])
    if SequenceMatcher(None, heading, title).find_longest_match().size < 5:
        return None
    for suffix in ("", "_high"):
        path = Path(images_dir) / f"{image}{suffix}.jpg"
        if path.is_file() and _align(frame, path, cv2, np) is not None:
            return cid
    return None


def recover_heading(scanner, frame, catalog, heading, images_dir):
    """Use a fragment to shortlist local art, never as an identity by itself."""
    from difflib import SequenceMatcher
    from pathlib import Path
    import cv2
    import numpy as np
    from src.services.scanner.finish_evidence import _align

    fragments = {heading} if heading else set()
    h, w = frame.shape[:2]
    band = frame[:int(h * .36)]
    gray = cv2.cvtColor(band, cv2.COLOR_BGR2GRAY)
    contrast = cv2.createCLAHE(clipLimit=3., tileGridSize=(8, 4)).apply(gray)
    enhanced = cv2.addWeighted(contrast, 2., cv2.GaussianBlur(contrast, (0, 0), 2), -1., 0)
    _, _, raw = scanner._run_ocr_on_crop(cv2.cvtColor(enhanced, cv2.COLOR_GRAY2BGR), "doctr")
    for names, _ in _rows(raw, "doctr", w, len(band), h, tilted=True):
        fragments.update(names)
        break
    fragments = {word for word in fragments if 6 <= len(word) <= 64}
    if not fragments:
        return None

    # A cropped or glared heading often leaves only a suffix. Select by
    # contiguous overlap, but use full similarity to rank common fragments.
    runs = {text[i:i + 6] for text in fragments for i in range(len(text) - 5)}
    scores = {}
    for name, ids in catalog.names.items():
        if not any(run in name for run in runs):
            continue
        score = max(SequenceMatcher(None, name, word).ratio() for word in fragments)
        if score < .5:
            continue
        for cid in ids:
            scores[cid] = max(score, scores.get(cid, 0))
    ranked = sorted(scores, key=lambda cid: (-scores[cid], cid))
    if len(ranked) > 3 and scores[ranked[3]] == scores[ranked[2]]:
        return None
    matches = set()
    for cid in ranked[:3]:
        images = {image for code in catalog.codes_by_card[cid]
                  for owner, _, image, _ in catalog.prints[code] if owner == cid}
        if len(images) != 1:
            continue
        path = Path(images_dir) / f"{next(iter(images))}.jpg"
        if path.is_file() and _align(frame, path, cv2, np) is not None:
            matches.add(cid)
    return next(iter(matches)) if len(matches) == 1 else None


def identity_from_strip(frame, catalog, token, images_dir):
    """Look up a localized or damaged token, then verify the actual art.

    The catalogue here may be English only. The lookup never produces a
    replacement code, rarity, language, or variant for the physical card.
    """
    from pathlib import Path
    import cv2
    import numpy as np
    from src.services.scanner.finish_evidence import _align

    if not re.fullmatch(r"[A-Z0-9]{2,6}-(?:EN|DE)[A-Z0-9]{3}", token) or token in catalog.prints:
        return None
    glyphs = str.maketrans("OIS", "015")
    key = token.replace("-DE", "-EN").translate(glyphs)
    matches = {(cid, image) for code, rows in catalog.prints.items()
               if code.translate(glyphs) == key for cid, _, image, _ in rows}
    if len(matches) != 1:
        return None
    cid, image = matches.pop()
    path = Path(images_dir) / f"{image}.jpg"
    if path.is_file() and _align(frame, path, cv2, np) is not None:
        return cid
    return None
