"""Small-print recovery from upright camera images, before contour selection."""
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

    patch = frame[int(h * .47):int(h * .76), int(w * .39):int(w * .98)]
    gray = cv2.cvtColor(patch, cv2.COLOR_BGR2GRAY)
    sharp = cv2.addWeighted(gray, 2.4, cv2.GaussianBlur(gray, (0, 0), 2), -1.4, 0)
    contrast = cv2.createCLAHE(clipLimit=3.).apply(sharp)
    texts, scores, _ = scanner._run_ocr_on_crop(cv2.cvtColor(contrast, cv2.COLOR_GRAY2BGR), "doctr")
    codes = {word.upper(): confidence for word, confidence in zip(texts, scores)
             if CODE.fullmatch(word.upper())}
    return [[title], sorted(codes)], codes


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
