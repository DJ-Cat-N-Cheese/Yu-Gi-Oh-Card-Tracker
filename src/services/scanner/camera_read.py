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
    names = {key for row, _ in rows for key in row if len(key) >= 5 and catalog.title_ids(key)}
    title = ""
    if rows and len(names) <= 1:
        first, words = rows[0]
        if names & first:
            key = next(iter(names))
            ids = catalog.title_ids(key)
            if len(ids) == 1:
                name = catalog.cards[next(iter(ids))]
                if len(key) >= 10 or tuple(name.casefold().split()) == words or (len(key) >= 8 and key not in catalog.names):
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
                 if score >= .5 and re.fullmatch(r"[A-Z0-9]{2,6}-(?:EN|DE|FR|IT|SP|PT)[A-Z0-9]{3}", word.upper())}
    # As in native OCR, only line zero may vote as the title. Preserve
    # competing rows for the manager to require an independent art match.
    lines = ["", *sorted(names)] if len(names) > 1 else [title]
    return [lines, sorted(codes or fragments)], codes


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
    for name in catalog.names:
        if not any(run in name for run in runs):
            continue
        score = max(SequenceMatcher(None, name, word).ratio() for word in fragments)
        if score < .5:
            continue
        for cid in catalog.title_ids(name):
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

    if not re.fullmatch(r"[A-Z0-9]{2,6}-(?:EN|DE|FR|IT|SP|PT)[A-Z0-9]{3}", token) or token in catalog.prints:
        return None
    glyphs = str.maketrans("OIS", "015")
    key = re.sub(r"-(DE|FR|IT|SP|PT)", "-EN", token).translate(glyphs)
    matches = {(cid, image) for code, rows in catalog.prints.items()
               if code.translate(glyphs) == key for cid, _, image, _ in rows}
    if len(matches) != 1:
        return None
    cid, image = matches.pop()
    path = Path(images_dir) / f"{image}.jpg"
    if path.is_file() and _align(frame, path, cv2, np) is not None:
        return cid
    return None


def aligned_headings(frame, catalog, images_dir, candidates):
    """Limit work and match the actual illustration, independent of title position."""
    from pathlib import Path
    import cv2
    from src.services.scanner.catalog_print import _aligned

    if len(candidates) > 4:
        return set()
    matches = set()
    for cid in candidates:
        images = {image for code in catalog.codes_by_card[cid]
                  for owner, _, image, _ in catalog.prints[code] if owner == cid}
        if len(images) != 1:
            continue
        path = Path(images_dir) / f"{next(iter(images))}.jpg"
        ref = cv2.imread(str(path)) if path.is_file() else None
        if ref is not None and _aligned(frame, ref) is not None:
            matches.add(cid)
    return matches


def recover_pair_identity(scanner, frame, catalog, images_dir):
    """Review-only rescue from primary pixels when both normal title reads failed."""
    from collections import Counter
    import cv2
    import numpy as np
    from src.core.utils import normalize_card_name
    from src.services.scanner.hybrid import STATS, _grams, _words

    h, w = frame.shape[:2]
    if h < 640 or w >= h:
        return None
    # Keep bright artwork out of the exposure calculation.
    top = cv2.cvtColor(frame[:int(h * .21)], cv2.COLOR_BGR2GRAY)
    clahe = cv2.createCLAHE(clipLimit=5.)
    residual = top.astype(float) - cv2.GaussianBlur(top, (0, 0), 6)
    titles = set()
    locales = {}

    def add_title(key):
        ids = catalog.title_ids(key)
        if ids:
            titles.update(ids)
            for cid in ids:
                locales.setdefault(cid, set()).add(catalog.aliases.get(key, (None, None))[1])

    def title_result(cid, signal):
        languages = locales.get(cid, set()) - {None}
        if languages - {"EN"}:
            return cid, signal, languages
        return cid, signal

    headings = []
    fragments = set()
    stacked = False
    for crop in (clahe.apply(top), np.clip(residual * 4 + 128, 0, 255).astype("uint8")):
        _, _, raw = scanner._run_ocr_on_crop(cv2.cvtColor(crop, cv2.COLOR_GRAY2BGR), "doctr")
        rows = list(_rows(raw, "doctr", w, len(top), h, tilted=True))
        if not rows:
            continue
        # The uppermost visible line can belong to a card underneath.
        # Keep each row separate and require foreground art on a stack.
        stacked |= len(rows) > 1
        headings.append(rows[0][0])
        for keys, _ in rows:
            for key in keys:
                if 10 <= len(key) <= 64:
                    fragments.add(key)
                    add_title(key)
    if not titles and len(headings) == 2:
        # A clipped attribute icon can leave one extra character. Require
        # the same distinctive start and end on the other filtered view.
        for key in headings[0]:
            if len(key) >= 13 and any(k.startswith(key[:5]) and k.endswith(key[-6:-1]) for k in headings[1]):
                add_title(key[:-1])
    if titles and not stacked:
        return title_result(next(iter(titles)), "Contrast-enhanced title") if len(titles) == 1 else None

    # A glared or partially cropped heading can still contain a long
    # contiguous run in a locally installed language. It only nominates
    # artwork. Never infer language or a print from a partial title.
    if fragments:
        runs = {text[i:i + 12] for text in fragments for i in range(len(text) - 11)}
        candidates = set(titles)
        if runs:
            for key, (cid, _) in catalog.aliases.items():
                if cid is not None and any(run in key for run in runs):
                    candidates.add(cid)
                    if len(candidates) > 4:
                        break
        if 0 < len(candidates) <= 4:
            matches = aligned_headings(frame, catalog, images_dir, candidates)
            if matches:
                return title_result(matches.pop(), "Heading and foreground artwork") if len(matches) == 1 else None
        if titles:
            return None

    # Only use uncommon rules words to shortlist illustrations. An effect
    # can refer to another card, so require a unique geometric match.
    body = cv2.cvtColor(frame[int(h * .54):int(h * .74)], cv2.COLOR_BGR2GRAY)
    texts, scores, _ = scanner._run_ocr_on_crop(cv2.cvtColor(clahe.apply(body), cv2.COLOR_GRAY2BGR), "doctr")
    votes = Counter()
    for word in _words(" ".join(t for t, score in zip(texts, scores) if score >= .45)):
        owners = catalog.words.get(word, ())
        if len(owners) <= 450:
            votes.update(owners)
    # A card often names itself in its effect. Use long prefixes to rank
    # candidates even when the last word is lost at the edge of the frame.
    body_text = normalize_card_name(" ".join(texts))
    for key, ids in catalog.names.items():
        if len(key) >= 16 and key[:16] in body_text:
            for cid in ids:
                votes[cid] += 16
    stats = set(STATS.findall(" ".join(texts).upper()))
    if len(stats) == 1:
        body_grams = _grams(body_text)
        for cid in catalog.stats.get(tuple(map(int, stats.pop())), ()):
            overlap = max((len(_grams(desc) & body_grams) for desc in catalog.descriptions[cid]), default=0)
            if overlap >= 12:
                votes[cid] += overlap
    ranked = votes.most_common(4)
    if len(ranked) == 4 and ranked[3][1] == ranked[0][1]:
        return None
    candidates = {cid for cid, count in ranked[:3] if count >= 3 and count == ranked[0][1]}
    matches = aligned_headings(frame, catalog, images_dir, candidates)
    return (matches.pop(), "Effect text and local artwork") if len(matches) == 1 else None


def foreground_print(scanner, frame, prior, evidence, images_dir):
    """Check a suspected exposed footer against both projected foregrounds."""
    from pathlib import Path
    import cv2
    from src.services.scanner import catalog_print

    # Only a stray serial may disagree. Never override another heading,
    # effect, language or a genuine competing print.
    if (len(evidence.codes) != 1 or len(evidence.primary_passcodes) != 1
            or len(evidence.signals["code"]) != 1 or evidence.needs_local_review()):
        return None
    catalog = evidence.catalog
    code = next(iter(evidence.codes))
    cid = next(iter(evidence.signals["code"]))
    if (cid in evidence.primary_passcodes or (evidence.headings | evidence.signals["similar title"]) != {cid}
            or any(ids - {cid} for key, ids in evidence.signals.items() if key != "passcode")
            or evidence.signals["passcode"] != evidence.primary_passcodes):
        return None
    accepted = {code}
    alias = code[:-3] + "O" + code[-2:]
    if code[-3] == "0" and alias not in catalog.prints:
        accepted.add(alias)
    if evidence._prior_codes - accepted:
        return None
    rows = catalog.prints.get(code, ())
    if ({owner for owner, *_ in rows} != {cid}
            or not catalog_print._EN.fullmatch(code)):
        return None
    images = {image for _, _, image, _ in rows}
    if len(images) != 1 or None in images:
        return None
    path = Path(images_dir) / f"{images.pop()}.jpg"
    reference = cv2.imread(str(path)) if path.is_file() else None
    if reference is None:
        return None
    # Filters of the same pixels are alternatives, never independent votes.
    for original, minimum in ((frame, .8), (prior, .6)):
        pair = catalog_print._aligned(original, reference)
        if pair is None:
            return None
        _, _, digits, labels = catalog_print._read(pair[0], scanner.doctr_model.reco_predictor)
        serials = {word for word, score in digits if score >= .85 and len(word) == 8 and word.isdecimal()}
        if serials != {f"{cid:08}"} or not any(word == f"{cid:08}" and score >= .9 for word, score in digits):
            return None
        if not any(word == code and score >= minimum for word, score in labels):
            return None
        for word, score in labels:
            if score < .45 or word in accepted or word == code.replace("-", ""):
                continue
            if CODE.fullmatch(word) or re.fullmatch(r"[A-Z0-9]{2,6}[A-Z]{1,3}[0-9]{2,4}", word):
                return None
    return cid, code
