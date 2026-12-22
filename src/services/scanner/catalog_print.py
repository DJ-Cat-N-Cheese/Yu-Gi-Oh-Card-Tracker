"""Verify one English catalog printing against foreground camera evidence."""
from pathlib import Path
import re

from src.services.scanner.finish_evidence import concrete_rarity
from src.services.scanner.hybrid import CODE

_EN = re.compile(r"([A-Z0-9]{2,6})-?EN([0-9]{3})")
_LIMITED_PREFIXES = re.compile(
    r"^(?:CT\d{2}|TN\d{2}|LC\d{2}|GLD\d|BPT|JUMP|JMP|JMPS|YMP1|MOV2?|MVP1|LART|"
    r"DDS|EDS|FMR|PCY|PCJ|PCK|ROD|SDD|TSC|WC\d{2}|YF\d{2}|YG\d{2}|SP\d+)-"
)
_LIMITED_SUFFIX = re.compile(r"-(?:EN|DE|FR|IT|SP|PT)(?:SE|SP)\d+$")
LIMITED_EDITION_CODES = (_LIMITED_PREFIXES.pattern, _LIMITED_SUFFIX.pattern)  # for the web app, in capital letters
_EN_PREFIX = re.compile(r"([A-Z0-9]{2,6})-EN")


def is_limited_edition_code(code):
    """True for Yu-Gi-Oh TCG sets/promos that are printed exclusively as Limited Edition."""
    if not code:
        return False
    upper = code.strip().upper()
    return bool(_LIMITED_PREFIXES.match(upper) or _LIMITED_SUFFIX.search(upper))


def _aligned(frame, reference):
    """Project only from inliers on the illustration, never from generic card text."""
    import cv2
    import numpy as np

    scale = 1080 / len(frame)
    if frame.shape[1] * scale > 2048:
        return None
    small = cv2.resize(frame, None, fx=scale, fy=scale, interpolation=cv2.INTER_AREA)
    art = cv2.resize(reference, (400, 583))[106:407, 48:350]
    sift = cv2.SIFT_create(contrastThreshold=.015)

    def attempt(clahe=None):
        def describe(image):
            gray = cv2.cvtColor(image, cv2.COLOR_BGR2GRAY)
            if clahe is not None:
                gray = clahe.apply(gray)
            points, features = sift.detectAndCompute(gray, None)
            return np.float32([p.pt for p in points]), features

        p, descriptors = describe(art)
        q, target = describe(small)
        if descriptors is None or target is None or len(p) < 10 or len(q) < 10:
            return None
        matches = [a for a, b in cv2.BFMatcher().knnMatch(descriptors, target, k=2)
                   if a.distance < .81 * b.distance]
        if len(matches) < 10:
            return None
        src = np.float32([p[m.queryIdx] for m in matches])
        dst = np.float32([q[m.trainIdx] for m in matches])
        matrix, mask = cv2.findHomography(src, dst, cv2.RANSAC, 4)
        if matrix is None or mask.sum() < max(10, .25 * len(matches)):
            return None
        if cv2.contourArea(cv2.convexHull(src[mask.ravel() != 0])) < 10000:
            return None
        corners = cv2.perspectiveTransform(np.float32([[[-48, -106], [352, -106],
                                                         [352, 477], [-48, 477]]]), matrix)[0]
        if (not cv2.isContourConvex(corners) or min(corners[1, 0] - corners[0, 0],
                                                     corners[2, 0] - corners[3, 0]) < 185
                or min(corners[3, 1] - corners[0, 1], corners[2, 1] - corners[1, 1]) < 300
                or not np.isfinite(corners).all()):
            return None
        to_card = np.array([[2.5, 0, 120], [0, 2.5, 265], [0, 0, 1]])
        warp = to_card @ np.linalg.inv(matrix) @ np.diag([scale, scale, 1])
        # Carry source coverage through the *same* interpolation as the pixels.
        # A missing corner is harmless, but extrapolation cannot supply evidence.
        card = cv2.warpPerspective(cv2.cvtColor(frame, cv2.COLOR_BGR2BGRA), warp, (1000, 1660))
        if not _visible(card, "art"):
            return None
        return card, int(mask.sum())

    result = attempt()
    if result is None:
        result = attempt(cv2.createCLAHE(clipLimit=3.0, tileGridSize=(8, 8)))
    return result


# Rectified coordinates include the full baseline search and filter margins.
_REGIONS = {
    "art": (180, 328, 820, 955),
    "title": (75, 58, 831, 134),
    "code": (684, 1024, 916, 1111),
    "serial": (36, 1373, 175, 1458),
    "edition": (170, 1373, 359, 1458),
}


def _visible(card, region):
    if card.shape[2] == 3:  # Existing BGR inputs from the single-photo review path.
        return True
    left, top, right, bottom = _REGIONS[region]
    return (card.shape[0] >= bottom and card.shape[1] >= right
            and bool((card[top:bottom, left:right, 3] == 255).all()))


def _read(card, recognize, paired=False, *, wide=False):
    """Batch narrow words. Multiple filters of a word still count as one exposure."""
    import cv2
    import numpy as np

    gray = cv2.cvtColor(card[:1458], cv2.COLOR_BGR2GRAY).astype('f')

    def baseline(y, left, right):
        stripe = gray[y-35:y+35, left:right]
        edges = np.abs(np.diff(stripe, axis=1)).mean(1)
        return y - 25 + np.argmax(np.convolve(edges, np.ones(20), 'valid'))

    footer = baseline(1416, 170, 350)
    code = baseline(1067, 726, 899)
    patches = []
    groups = []
    windows = [
        (0, "edition", footer, 177, 212), (0, "edition", footer, 172, 221), (0, "edition", footer, 179, 226),
        (1, "edition", footer, 173, 359), (2, "serial", footer, 36, 175), (3, "code", code, 698, 905),
    ]
    if paired:
        # Keep the numeral separate from the superscript. Account for
        # projection drift without cutting off the family prefix.
        windows.extend((0, "edition", footer, x, x + width)
                       for width, starts in ((26, (173, 177, 181, 185)), (20, (181, 185))) for x in starts)
        windows.append((1, "edition", footer, 195, 359))
        windows.extend((3, "code", code, x, x + 211) for x in (684, 691, 698, 705))
    else:
        windows.extend(((3, "code", code, 726, 899), (3, "code", code, 716, 905)))
    if wide and (card.shape[2] == 3 or (card[1024:1111, 620:916, 3] == 255).all()):
        # Link cards can start the set family further left.
        windows.extend((3, "code", code, x, 901) for x in (620, 630, 640, 650))
    for group, region, y, left, right in windows:
        if not _visible(card, region) or (region == "serial" and not _visible(card, "edition")):
            continue
        for radius in (13, 17):
            patch = gray[y-radius:y+radius, left:right]
            for image in (patch, patch - cv2.GaussianBlur(patch, (0, 0), 4)):
                low, high = np.percentile(image, (1, 99))
                value = np.clip((image-low)*255/max(1, high-low), 0, 255).astype('uint8')
                patches.append(cv2.cvtColor(value, cv2.COLOR_GRAY2RGB))
                groups.append(group)
    results = ([], [], [], [])
    if patches:
        for group, (word, score) in zip(groups, recognize(patches)):
            results[group].append((word.strip().upper(), float(score)))
    return results


def _first(readings):
    # The copyright and passcode are deliberately outside the two edition crops.
    if any(("LIMIT" in w or "2ND" in w or "AUFLAGE" in w) and s > .5
           for digit, edition, _, _ in readings for w, s in digit + edition):
        return False
    digit, edition, _, _ = readings[0]
    if (any(w in ("1", "1ST") and s >= .85 for w, s in digit)
            and any("EDITION" in w and s >= .9 for w, s in edition)):
        return True
    if len(readings) > 1:
        d1, e1, _, _ = readings[1]
        return (any(w in ("1", "1ST") and s >= .55 for w, s in digit)
                and any("EDITION" in w and s >= .9 for w, s in edition)
                and any(w in ("1", "1ST") and s >= .85 for w, s in d1)
                and any("EDITION" in w and s >= .9 for w, s in e1))
    return False


def _resolve_edition(readings, code):
    """Resolve ``("1st Edition" | "Limited Edition", confidence)`` from aligned footer crops.

    Unlimited cards have no ``EDITION`` text at all. On non-Limited-Edition sets, reading
    ``EDITION`` cleanly (without ``LIMIT`` / ``2ND`` / ``AUFLAGE``) proves 1st Edition even
    when the small superscript ``1st`` is blurred. On Limited-Edition-only sets/promos,
    ``LIMITED EDITION`` (or ``EDITION`` without ``1ST``) resolves ``Limited Edition``.
    """
    if any(("2ND" in w or "AUFLAGE" in w) and s > .5
           for digit, edition, _, _ in readings for w, s in digit + edition):
        return None
    limited_set = is_limited_edition_code(code)
    has_limit = any("LIMIT" in w and s > .5
                    for digit, edition, _, _ in readings for w, s in digit + edition)
    if limited_set:
        if any(w == "1ST" and s >= .85 for digit, _, _, _ in readings for w, s in digit):
            return None
        ed_scores = [s for _, ed, _, _ in readings for w, s in ed if "EDITION" in w or "LIMIT" in w]
        if has_limit or any(s >= .85 for s in ed_scores):
            return "Limited Edition", max(ed_scores, default=.9)
        return None
    if has_limit:
        return None
    if _first(readings):
        marker = max(s for d, _, _, _ in readings for w, s in d if w in ("1", "1ST"))
        phrase = max(s for w, s in readings[0][1] if "EDITION" in w)
        return "1st Edition", min(marker, phrase)
    # Non-Limited set: "EDITION" is never printed on Unlimited cards. Require strong
    # EDITION reads across the exposure(s), non-empty ink in the digit crop, and no
    # "L"/"2" prefix in the digit crop that could be a clipped "LIMITED" or "2ND".
    ed0 = max((s for w, s in readings[0][1] if "EDITION" in w), default=0.)
    ed1 = max((s for w, s in readings[1][1] if "EDITION" in w), default=0.) if len(readings) > 1 else 0.
    has_digit_ink = any(w and s >= .4 for w, s in readings[0][0])
    bad_digit = any(w.startswith(("L", "2")) and s >= .4
                    for d, _, _, _ in readings for w, s in d)
    if has_digit_ink and not bad_digit and ((ed0 >= .90 and ed1 >= .90) or (ed0 >= .95 and ed1 >= .75)):
        return "1st Edition", min(ed0, ed1)
    return None


def _below_card(card, recognize, serial):
    """Prove the exact reported serial is visible *outside* the top card."""
    import cv2
    import numpy as np

    # Leave a gap below the projected bottom edge (1458). Search only the
    # lower-left corner of the stack, guided by horizontal text gradients.
    if card.shape[2] == 4 and not (card[1480:, :340, 3] == 255).all():
        return False
    gray = cv2.cvtColor(card[1480:, :340], cv2.COLOR_BGR2GRAY).astype("f")
    if len(gray) < 40:
        return False
    edges = np.abs(np.diff(gray[:, 50:220], axis=1)).mean(1)
    center = 10 + np.argmax(np.convolve(edges, np.ones(20), "valid"))
    batch = []
    for y in range(center - 6, center + 7, 3):
        if 15 <= y <= len(gray) - 15:
            for x in range(0, 176, 16):
                patch = gray[y-15:y+15, x:x+149]
                low, high = np.percentile(patch, (1, 99))
                value = np.clip((patch-low)*255/max(1, high-low), 0, 255).astype("uint8")
                batch.append(cv2.cvtColor(value, cv2.COLOR_GRAY2RGB))
    return bool(batch) and any(word == f"{serial:08}" and score >= .9
                               for word, score in recognize(batch))


def _is_unlisted_lookalike(word, code, catalog):
    """True when ``word`` is NOT in the catalog and is strictly an OCR look-alike or
    single-character border bleed of ``code`` (never a foreign or different real code)."""
    from src.services.scanner import ocr_confusion

    if word in catalog.prints:
        return False
    clean = _clean_veto(word)
    if clean == code or clean == code.replace("-", ""):
        return True
    if clean in catalog.prints:
        return False
    if re.fullmatch(r"[A-Z0-9]{2,6}-?(?:DE|FR|IT|JP|PT|KR|ES|SP|G|F|I|S|P)[0-9]{2,4}", clean):
        return False
    if len(clean) == len(code):
        diffs = [(a, b) for a, b in zip(clean, code) if a != b]
        if 1 <= len(diffs) <= 3 and all(
            b in ocr_confusion.LOOKALIKE.get(a, ()) or (a, b) in {("U", "0"), ("0", "U")}
            for a, b in diffs
        ):
            return True
    if len(clean) == len(code) + 1 and (clean.endswith(code) or clean.startswith(code)):
        return True
    return False


def _matches_single_print_strip(word, code, catalog):
    """True when an unlisted docTR strip read matches ``code`` (the card's only printing)
    via look-alike glyphs, preserving the EN marker and never matching a foreign code."""
    from src.services.scanner import ocr_confusion

    if word in catalog.prints:
        return False
    clean = _clean_veto(word)
    if clean in catalog.prints:
        return False
    if re.fullmatch(r"[A-Z0-9]{2,6}-?(?:DE|FR|IT|JP|PT|KR|ES|SP|G|F|I|S|P)[0-9]{2,4}", clean):
        return False
    if "EN" not in clean:
        return False
    no_dash = code.replace("-", "")
    cand = clean.replace("-", "")
    if len(cand) != len(no_dash):
        return False
    extra = {("U", "0"), ("0", "U"), ("I", "T"), ("T", "I"), ("1", "T"), ("T", "1"), ("I", "F"), ("F", "I")}
    diffs = [(a, b) for a, b in zip(cand, no_dash) if a != b]
    return len(diffs) <= 4 and all(
        b in ocr_confusion.LOOKALIKE.get(a, ()) or (a, b) in extra
        for a, b in diffs
    )


def resolve(catalog, cid, readings, current_codes, previous_codes, *, visual_rarity=None):
    """Intersect observed code fragments with the full identity shortlist.

    An exact alternate code or foreign language vetoes a correction. For a
    missing final digit require the same prefix on both camera exposures.
    """
    codes = catalog.codes_by_card[cid]
    exact = set()
    prior_exact = set()
    veto = set()
    label_veto = []  # (frame_index, word, score)
    partial = []
    for i, (_, _, _, labels) in enumerate(readings):
        fragments = set()
        raw = current_codes if i == 0 else previous_codes
        for word in raw:
            if word not in catalog.prints and re.fullmatch(r"[A-Z0-9]{3,5}-EN[0-9]{2}", word):
                continue  # Checked against the final code below, never a vote.
            veto.add(word)
        for word, score in labels:
            if score < .45:
                continue
            full = _EN.fullmatch(word)
            if full:
                code = "-EN".join(full.groups())
                # Wide crops can prepend a stray letter from adjacent art.
                # Unknown, unseparated text is not a printing observation.
                if code in catalog.prints or score >= .95 or ("-" in word and score >= .9):
                    label_veto.append((i, code, score))
                    if i == 0 and score >= .6:
                        exact.add(code)
                    elif i == 1 and score >= .75 and code in codes:
                        prior_exact.add(code)
            elif (re.fullmatch(r"[A-Z0-9]{3,5}-EN[0-9]{2}", word)
                  and word not in catalog.prints):
                if score >= .85:
                    fragments.add(word)
            elif re.fullmatch(r"[A-Z0-9]{2,6}-?(?:DE|FR|IT|JP|PT|KR|ES|SP|G|F|I|S|P)[0-9]{3}", word):
                return None
            elif CODE.fullmatch(word):
                label_veto.append((i, word, score))
        partial.append(fragments)
    source = "read"
    if exact:
        compatible = exact & codes
    else:
        compatible = set()
        if len(prior_exact) == 1:
            cand = next(iter(prior_exact))
            # Accept a literal prior-frame read only when the primary frame also saw
            # an unlisted look-alike of the same code on the aligned strip.
            if any(score >= .6 and _is_unlisted_lookalike(word, cand, catalog)
                   for word, score in readings[0][3]):
                compatible = {cand}
        if not compatible:
            shared = partial[0] & partial[1]
            compatible = {c for c in codes if c[:-1] in shared}
            if compatible:
                source = "partial"
        if not compatible and len(codes) == 1 and len(readings) >= 2:
            only_code = next(iter(codes))
            if (any(s >= .6 and _matches_single_print_strip(w, only_code, catalog) for w, s in readings[0][3])
                    and any(s >= .45 and _matches_single_print_strip(w, only_code, catalog) for w, s in readings[1][3])):
                compatible = {only_code}
                source = "single_print_strip"
        if not compatible and len(readings) >= 2:
            # Unambiguous set-family narrowing: if the set prefix + EN is read on the
            # strip (with unreadable trailing digits, not a conflicting 3-digit number)
            # and uniquely selects one catalog printing of this card, resolve it.
            def _prefix_only(labels, thresh):
                out = set()
                for w, s in labels:
                    if s < thresh:
                        continue
                    clean = _clean_veto(w)
                    if _EN.fullmatch(clean):
                        continue  # full 3-digit code must match via exact/prior_exact, not prefix
                    m = _EN_PREFIX.match(clean)
                    if m:
                        out.add(m.group(1) + "-EN")
                return out

            shared_fam = _prefix_only(readings[0][3], .75) & _prefix_only(readings[1][3], .60)
            if len(shared_fam) == 1:
                fam = next(iter(shared_fam))
                matches = {c for c in codes if c.startswith(fam)}
                if len(matches) == 1:
                    compatible = matches
                    source = "prefix"
    if len(compatible) != 1:
        return None
    code = next(iter(compatible))
    if (veto | exact) - compatible:
        return None
    best_by_frame = [
        max((s for w, s in labels if w in (code, code.replace("-", ""))), default=0.)
        for _, _, _, labels in readings
    ]
    for i, word, score in label_veto:
        if word == code:
            continue
        if source == "single_print_strip" and _matches_single_print_strip(word, code, catalog):
            continue
        # Only forgive a weaker unlisted look-alike retry on the same frame
        # (or on frame 0 when frame 1 supplied the literal read).
        best = best_by_frame[i] if best_by_frame[i] > 0 else (best_by_frame[1] if i == 0 and not exact else 0.)
        if not (_is_unlisted_lookalike(word, code, catalog) and score < best):
            return None
    variants = catalog.prints[code]
    if any(not code.startswith(prefix) for prefix in partial[0] | partial[1] | set(current_codes) | set(previous_codes)):
        return None
    if not _EN.fullmatch(code):
        return None
    if len(variants) == 1:
        owner, rarity, image, variant = next(iter(variants))
        if owner != cid or not concrete_rarity(rarity) or not image or not variant:
            return None
        return code, rarity, image, variant, source
    if len(variants) > 1 and visual_rarity and source == "read":
        tier, _ = visual_rarity
        matches = [row for row in variants
                   if row[0] == cid and row[1] == tier and row[2] and row[3] and concrete_rarity(row[1])]
        if len(matches) == 1:
            owner, rarity, image, variant = matches[0]
            return code, rarity, image, variant, "visual_rarity"
    return None


def _projected_review(report, evidence, readings, frame, images_dir):
    """Offer one code without selecting a rarity or resolving a copy.

    Both illustrations have already aligned. Require a matching heading
    or a repeated print code. Only the leading numeric zero may compete with O.
    """
    from src.services.scanner.finish_evidence import finish_review

    match = report["match_result"]
    suggestion = match["suggestion"]
    cid = suggestion["card_id"]
    language = report.get("language_analysis") or {}
    if (suggestion.get("set_code") or evidence.supported_ids() != {cid}
            or language.get("confidence", 0) >= .9 and language.get("language") != "EN"):
        return
    catalog = evidence.catalog
    observed = set(evidence.codes | evidence._prior_codes)
    primary = {evidence.recheck_print} if evidence.recheck_print else set()
    for i, (_, _, _, labels) in enumerate(readings):
        for word, score in labels:
            if score < .45:
                continue
            full = _EN.fullmatch(word)
            if full:
                word = "-EN".join(full.groups())
            elif not CODE.fullmatch(word):
                if re.fullmatch(r"[A-Z0-9]{2,6}(DE|FR|IT|JP|PT|KR|ES|SP|G|F|I|S|P)[0-9]{3}", word):
                    return
                continue
            observed.add(word)
            if not i and score >= .8:
                primary.add(word)
    exact = [code for code in primary if code in catalog.prints and _EN.fullmatch(code)]
    if len(exact) != 1:
        return
    code = exact[0]
    rows = catalog.prints[code]
    if {row[0] for row in rows} != {cid}:
        return
    for other in observed - {code}:
        if other in catalog.prints or code[-3] != "0" or other != code[:-3] + "O" + code[-2:]:
            return
    read = report.get("best_ocr")
    if any(v and v != code for v in (getattr(read, "set_id", None), report.get("strip_code"))):
        return
    suggestion["set_code"] = code
    detail = match["hybrid"]
    detail["codes"] = sorted(observed)
    detail["signals"].append("Projected code and artwork · confirm printing")
    detail.pop("finish", None)
    finish_review(match, rows, frame, images_dir)
    return True


def _record_placement(state, options, cid, image):
    """Only adjacent verified captures from the same camera page can disprove a copy."""
    page = options.get("preview_page")
    index = options.get("placement_index")
    if state is None or not page or not isinstance(index, int) or index < 1:
        return False
    previous = getattr(state, "verified_placement", None)
    state.verified_placement = (page, index, cid, image)
    return bool(previous and previous[:2] == (page, index - 1)
                and previous[2] != cid and previous[3] != image)


def _clean_veto(word):
    """Clean punctuation for negative checks only. Never creates a vote."""
    return "".join(word.split()).strip(".,:")


def _prior_print(frames, scanner, evidence, readings, cid):
    """Use a literal previous-frame print for a blurred current suffix.

    Require agreement between accurate Vision and the foreground projection.
    The current frame must independently bind that same family and suffix
    to its own illustration, identity, serial, edition and effect.
    """
    from src.services.scanner.line_review import _tokens

    if (evidence.codes or evidence._prior_codes or evidence.print_conflict
            or evidence.headings != {cid} or evidence.title_languages - {"EN"}
            or evidence.signals["stats + effect"] != {cid}
            or not any(w == f"{cid:08}" and s >= .95 for w, s in readings[0][2])
            or not _first(readings[::-1])):
        return
    catalog = evidence.catalog
    exact = {w for w, score in readings[1][3]
             if score >= .6 and w in catalog.codes_by_card[cid] and _EN.fullmatch(w)}
    if len(exact) != 1:
        return
    code = exact.pop()
    glyphs = str.maketrans("OIS", "015")

    def supports(word):
        return (word[:-3] == code[:-3] and word[-3:].translate(glyphs) == code[-3:]
                and (word == code or word not in catalog.prints))

    def contradicts(word):
        word = _clean_veto(word)
        return (not supports(word) and (word in catalog.prints or CODE.fullmatch(word)
                or re.fullmatch(r"[A-Z0-9]{2,6}-?[A-Z]{1,3}[0-9]{2,4}", word)
                or re.fullmatch(r"[A-Z0-9]{2,6}-?(?:EN|DE|FR|IT|JP|PT|KR|ES|SP)[0-9OIS]{3}", word)))

    for index, (_, _, _, labels) in enumerate(readings):
        if (not any(score >= .8 and supports(word) for word, score in labels)
                or any(contradicts(word) for word, score in labels if score >= .45)):
            return
        proof = []
        tokens = _tokens(frames[index], scanner.doctr_model.reco_predictor, proof)
        native = {w for w, score in proof if score is None}
        if (any(contradicts(w) for w in set(tokens) | native)
                or not any(supports(w) for w in native)
                or (index == 1 and code not in native)):
            return
    return code, max(s for w, s in readings[1][3] if w == code)


def _glare_fallback(report, evidence, cid, chosen_image, al0, scanner, options, state, *, history_only=False):
    """When heavy foil glare blocks full 2-frame SIFT alignment, still auto-accept if
    title, unambiguous set/code, single concrete rarity, and edition are all clear."""
    detail = (report.get("match_result") or {}).get("hybrid") or {}
    if (history_only or detail.get("numeric_code_review") or detail.get("conflict")
            or evidence.headings != {cid} or evidence.corrections or evidence.needs_local_review()
            or len(evidence.codes) != 1):
        return False
    catalog = evidence.catalog
    codes = catalog.codes_by_card[cid]
    token = next(iter(evidence.codes))
    if token in codes:
        code = token
    else:
        m = _EN_PREFIX.match(token)
        if not m or _EN.fullmatch(token):
            return False
        fam_matches = {c for c in codes if c.startswith(m.group(1) + "-EN")}
        if len(fam_matches) != 1:
            return False
        code = next(iter(fam_matches))
    if not _EN.fullmatch(code) or (evidence._prior_codes - {code, token}):
        return False
    read = report.get("best_ocr")
    language = report.get("language_analysis") or {}
    if (any(v and v != code for v in (getattr(read, "set_id", None), report.get("strip_code")))
            or (language.get("confidence") or 0) >= .9 and language.get("language") != "EN"
            or (not is_limited_edition_code(code)
                and "LIMIT" in (getattr(read, "roi_1st_ed_text", None) or "").upper())):
        return False
    variants = catalog.prints.get(code, ())
    if len(variants) != 1:
        return False
    owner, rarity, image, variant = next(iter(variants))
    if owner != cid or image != chosen_image or not concrete_rarity(rarity) or not variant:
        return False
    # Confirm edition from aligned primary frame if available (never override r0 veto);
    # only fall back to classic edition_analysis when primary frame could not align.
    ed_res = None
    if al0 is not None and scanner is not None and getattr(scanner, "doctr_model", None) is not None:
        r0 = _read(al0[0], scanner.doctr_model.reco_predictor, True)
        if any(w.isdecimal() and len(w) == 8 and s >= .85 and int(w) != cid for w, s in r0[2]):
            detail["conflict"] = True
            return False
        if any(s >= .45 and (re.fullmatch(r"[A-Z0-9]{2,6}-?(?:DE|FR|IT|JP|PT|KR|ES|SP|G|F|I|S|P)[0-9]{3}", w)
                             or (w in catalog.prints and w != code))
               for w, s in r0[3]):
            return False
        ed_res = _resolve_edition([r0], code)
    elif al0 is None:
        ed = report.get("edition_analysis") or {}
        expected = "Limited Edition" if is_limited_edition_code(code) else "1st Edition"
        if ed.get("accepted") and (ed.get("confidence") or 0) >= .9 and ed.get("edition") == expected:
            ed_res = (ed["edition"], float(ed["confidence"]))
    if ed_res is None:
        return False
    copy = options.get("gate_reason") == "possible_copy" or report.get("capture_review") == "possible_copy"
    distinct = _record_placement(state, options, cid, chosen_image)
    if copy and not distinct:
        return False
    edition_label, edition_score = ed_res
    proof = dict(code_source="glare_fallback", rarity_source="catalog", lower_card_excluded=False,
                 distinct_placement=copy, inliers=[al0[1]] if al0 is not None else [])
    if copy:
        report.pop("capture_review", None)
        report["distinct_placement"] = True
    _accept(report, catalog, cid, (code, rarity, image, variant, "glare_fallback"),
            proof, edition_score, .9, 1., edition=edition_label)
    return True


def verify(report, evidence, frames, scanner, images_dir, *, options=None, state=None):
    """Upgrade only a supported title. Return nothing on any unresolved field."""
    if evidence.needs_local_review():
        return
    options = options or {}
    match = report.get("match_result") or {}
    detail = match.get("hybrid") or {}
    cid = (match.get("suggestion") or {}).get("card_id")
    outside = evidence.supported_ids() - {cid}
    stack = (getattr(evidence, "passcode_only_conflict", False) and len(outside) == 1
             and evidence.headings == {cid} and not evidence.codes)
    heading = (evidence.headings or evidence.signals["similar title"]) == {cid}
    corroborated_serial = (evidence.signals["passcode"] == {cid}
                           and (evidence.signals["stats + effect"] == {cid}
                                or evidence.signals["code"] == {cid}))
    anchored_id = heading or corroborated_serial
    # An isolated literal print can be rechecked for a review suggestion.
    # It is never enough to count as a title for automatic acceptance.
    check_code = (evidence.recheck_print or (len(evidence.codes) == 1
                  and evidence.signals["code"] == {cid} and not evidence._prior_codes))
    # A print-only conflict may still identify the preceding placement.
    # This never permits a write for that placement.
    history_only = detail.get("numeric_code_review") or (detail.get("conflict", True) and not stack)
    if (not cid or evidence.model or (outside and not stack)
            or (history_only and not (state is not None and anchored_id and evidence.signals["code"] == {cid}))
            or cid not in evidence.supported_ids()
            or not (anchored_id or check_code and not match["suggestion"].get("set_code"))
            or report.get("capture_review") not in (None, "possible_copy")
            or report.get("incomplete_index")):
        return
    catalog = evidence.catalog
    raw_images = {image for code in catalog.codes_by_card[cid]
                  for owner, _, image, _ in catalog.prints[code] if owner == cid}
    if not raw_images or not all(raw_images) or len(raw_images) > 4:
        return
    images = sorted(raw_images)
    paths = [Path(images_dir) / f"{img_id}.jpg" for img_id in images]
    if not all(p.is_file() for p in paths):
        return
    import cv2

    chosen_image = None
    pair = None
    if len(images) == 1:
        reference = cv2.imread(str(paths[0]))
        if reference is None:
            return
        pair = [_aligned(frame, reference) for frame in frames]
        if not all(pair):
            al0 = pair[0] if pair else None
            if not stack and _glare_fallback(
                    report, evidence, cid, images[0], al0, scanner, options, state, history_only=history_only):
                return
            # A corroborated title + passcode still identifies this placement so the
            # next card's distinct-placement check is not falsely broken by foil glare.
            if (evidence.headings == {cid} and evidence.signals["passcode"] == {cid}
                    and not detail.get("conflict") and not stack):
                _record_placement(state, options, cid, images[0])
            return
        chosen_image = images[0]
    else:
        # Multi-artwork card: every candidate artwork must be available so no
        # missing reference can leave another artwork uncontested.
        scored = []
        for img_id, path in zip(images, paths):
            ref = cv2.imread(str(path))
            if ref is None:
                return
            al0 = _aligned(frames[0], ref)
            if al0 and al0[1] >= 30:
                scored.append((al0[1], img_id, ref, al0))
        if not scored:
            return
        scored.sort(key=lambda x: x[0], reverse=True)
        if len(scored) > 1 and scored[0][0] - scored[1][0] < 15:
            return
        _, chosen_image, ref, al0 = scored[0]
        al_rest = [_aligned(frame, ref) for frame in frames[1:]]
        if not all(al_rest):
            return
        pair = [al0, *al_rest]
    readings = [_read(card, scanner.doctr_model.reco_predictor, True) for card, _ in pair]
    if any(w.isdecimal() and len(w) == 8 and score >= .85 and int(w) != cid
           for _, _, digits, _ in readings for w, score in digits):
        detail["conflict"] = True
        return
    if history_only:
        exact = (evidence.codes | evidence._prior_codes) & catalog.codes_by_card[cid]
        if len(exact) != 1:
            return
        printing = next(iter(exact))
        alias = printing[:-3] + "O" + printing[-2:]
        if (re.fullmatch(r"[A-Z0-9]{2,6}-EN0[0-9]{2}", printing) and alias not in catalog.prints
                and evidence.codes | evidence._prior_codes == {printing, alias}
                and all(n >= 30 and all(_visible(card, key) for key in _REGIONS) for card, n in pair)
                and any(word == printing and score >= .6
                        for _, _, _, labels in readings for word, score in labels)):
            _record_placement(state, options, cid, chosen_image)
        return
    if not anchored_id:
        # A repeated code, even when backed by the same artwork twice, is
        # only a review suggestion without a corroborating title.
        repeated = any(w in evidence.codes and score >= .7
                       for w, score in readings[1][3])
        if (evidence.recheck_print or repeated) and all(_visible(card, "code") for card, _ in pair):
            _projected_review(report, evidence, readings, frames[0], images_dir)
        return
    if stack:
        if not any(w == f"{cid:08}" and score >= .85 for w, score in readings[0][2]):
            return
        if not _below_card(pair[0][0], scanner.doctr_model.reco_predictor, next(iter(outside))):
            return
    visible = all(_visible(card, key) for card, _ in pair for key in _REGIONS)
    # A fuzzy heading alone cannot establish that the stack changed.
    # Require the printed serial and a literal print on both aligned cards.
    paired_codes = [
        {w for w, score in labels if score >= .7 and w in catalog.codes_by_card[cid]}
        for _, _, _, labels in readings
    ]
    serial_match = any(w == f"{cid:08}" and score >= .9 for w, score in readings[0][2])
    shared = paired_codes[0] & paired_codes[1]
    identified = evidence.headings or (serial_match and (len(shared) == 1 or corroborated_serial))
    any_card_code = any(paired_codes)
    anchor_ok = identified or (evidence.signals["similar title"] == {cid} and (serial_match or any_card_code))
    distinct = bool(visible and identified and not stack
                    and _record_placement(state, options, cid, chosen_image))
    if visible and not identified and anchor_ok and not stack:
        _record_placement(state, options, cid, chosen_image)
    if serial_match and len(shared) == 1:
        # An inferior O/0 retry of the same pixels is not an alternate
        # printing. Keep both original frame reads and any real competitor.
        literal = next(iter(shared))
        alias = literal[:-3] + "O" + literal[-2:]
        if (literal[-3:].startswith("0") and alias not in catalog.prints
                and _EN.fullmatch(literal)):
            for _, _, _, labels in readings:
                best = max(score for word, score in labels if word == literal)
                labels[:] = [(w, s) for w, s in labels if w != alias or s >= best]
    visual = report.get("rarity_analysis") or {}
    vis_conf = visual.get("rarity_confidence") or 0.
    visual_rarity = (
        (visual["visual_tier"], float(vis_conf))
        if (visual.get("visual_tier") and visual.get("rarity_auto_accept")
            and not visual.get("ambiguity") and vis_conf >= .90)
        else None
    )
    resolution = resolve(catalog, cid, readings, evidence.codes, evidence._prior_codes,
                         visual_rarity=visual_rarity)
    line = None
    prior_edition = report.get("edition_analysis") or {}
    if (not resolution and visible and not stack and _first(readings)
            and (not prior_edition.get("accepted") or prior_edition.get("edition") == "1st Edition")):
        from src.services.scanner.line_review import corroborated_line
        line = corroborated_line(frames[0], scanner, evidence, readings, cid)
        if not line and options.get("gate_reason") == "new_card" and not report.get("capture_review"):
            line = _prior_print(frames, scanner, evidence, readings, cid)
        if line:
            key, _ = line
            variants = catalog.prints[key]
            if len(variants) == 1:
                owner, rarity, image, variant = next(iter(variants))
                if owner == cid and concrete_rarity(rarity) and image and variant:
                    resolution = key, rarity, image, variant, "read"
    if not resolution:
        if not stack and _projected_review(report, evidence, readings, frames[0], images_dir):
            return
        # Keep the existing review path, but do not preselect a catalog
        # printing against a different code seen in the projected strip.
        if any(s >= .45 and (CODE.fullmatch(w) or re.fullmatch(r"[A-Z0-9]{2,6}[A-Z]{2}[0-9]{2,4}", w))
               for _, _, _, words in readings for w, s in words):
            detail["print_unresolved"] = True
            detail["projected_words"] = sorted({w for _, _, _, words in readings
                                                for w, s in words if s >= .45 and len(w) <= 16})
        return
    code, rarity, image, variant, source = resolution
    if image != chosen_image:
        return
    best_by_frame = [
        max((s for w, s in labels if w in (code, code.replace("-", ""))), default=0.)
        for _, _, _, labels in readings
    ]
    for i, (_, _, _, labels) in enumerate(readings):
        best = best_by_frame[i] if best_by_frame[i] > 0 else (best_by_frame[1] if i == 0 and len(best_by_frame) > 1 else 0.)
        for word, score in labels:
            clean = _clean_veto(word)
            if (score >= .45 and word != clean and clean not in {code, code.replace("-", "")}
                    and not (source == "single_print_strip" and _matches_single_print_strip(word, code, catalog))
                    and not (_is_unlisted_lookalike(word, code, catalog) and score < best)
                    and (clean in catalog.prints or CODE.fullmatch(clean)
                         or re.fullmatch(r"[A-Z0-9]{2,6}[A-Z]{2}[0-9]{3}", clean))):
                return
    read = report.get("best_ocr")
    edition = report.get("edition_analysis") or {}
    language = report.get("language_analysis") or {}
    expected_ed = "Limited Edition" if is_limited_edition_code(code) else "1st Edition"
    if (any(v and v != code for v in (getattr(read, "set_id", None), report.get("strip_code")))
            or (language.get("confidence") or 0) >= .9 and language.get("language") != "EN"
            or (not is_limited_edition_code(code)
                and "LIMIT" in (getattr(read, "roi_1st_ed_text", None) or "").upper())
            or edition.get("accepted") and edition.get("edition") != expected_ed
            and not (edition.get("edition") == "Unlimited" and edition.get("ink_ratio") == 0)):
        return
    serial = max((s for w, s in readings[0][2] if w == f"{cid:08}"), default=0.)
    if not evidence.headings and serial < .9:
        return
    # Use the strongest read per physical region. Retries are never votes.
    observed = code if source != "partial" else code[:-1]
    if source in ("read", "visual_rarity"):
        strength = max((s for _, _, _, labels in readings for w, s in labels
                        if w in (observed, observed.replace("-", ""))), default=0.)
    elif source == "single_print_strip":
        strength = max((s for w, s in readings[0][3]
                        if _matches_single_print_strip(w, code, catalog)), default=0.)
    elif source == "prefix":
        fam = code.partition("-")[0] + "-EN"
        strength = max((s for w, s in readings[0][3] if _clean_veto(w).startswith(fam)), default=0.)
    else:
        strength = max((s for w, s in readings[0][3]
                        if w in (observed, observed.replace("-", ""))), default=0.)
    if line:
        strength = line[1]
    if source in ("read", "single_print_strip", "prefix", "visual_rarity") and strength < .9 and serial < .85:
        return
    if stack and source != "read":
        return
    if not stack:
        match["suggestion"]["set_code"] = code
        detail["catalog_source"] = source
    detail["signals"].append(f"Artwork on both frames · {code} ({source}) · catalog rarity {rarity}")
    copy = options.get("gate_reason") == "possible_copy" or report.get("capture_review") == "possible_copy"
    if copy and (not distinct or stack):
        return
    if not visible:
        return
    ed_res = _resolve_edition(readings, code)
    if ed_res is None:
        return
    edition_label, edition_score = ed_res
    print_score = strength if source != "partial" else min(
        strength, max(s for w, s in readings[1][3] if w == observed))
    rarity_src = "visual" if source == "visual_rarity" else "catalog"
    rarity_conf = visual_rarity[1] if (source == "visual_rarity" and visual_rarity) else 1.
    proof = dict(code_source=source, rarity_source=rarity_src, lower_card_excluded=stack,
                 distinct_placement=copy, inliers=[n for _, n in pair])
    if line:
        proof["line_verified"] = True
    if copy:
        report.pop("capture_review", None)
        report["distinct_placement"] = True
    _accept(report, catalog, cid, resolution, proof, edition_score, print_score,
            1. if evidence.headings else serial, edition=edition_label, rarity_confidence=rarity_conf)


def _accept(report, catalog, cid, resolution, proof, edition_score, print_score, identity_score,
            *, edition="1st Edition", language="EN", rarity_confidence=1.):
    code, rarity, image, variant, _ = resolution
    confidence = min(edition_score, print_score, rarity_confidence)
    first_ed = edition == "1st Edition"
    candidate = dict(card_id=cid, name=catalog.cards[cid], image_id=image, variant_id=variant,
                     set_code=code, rarity=rarity, score=round(confidence * 100), confidence=confidence)
    report.update(first_edition=first_ed, review_reason=None, edition_analysis=dict(
        first_edition=first_ed, edition=edition, confidence=edition_score, accepted=True),
        match_result=dict(candidates=[candidate], hybrid_verified=True, catalog_evidence=proof,
                          ambiguity=False, identity_confident=True, auto_accept=True,
                          language=language, language_source="set_code", language_confidence=1.,
                          card_confidence=identity_score, rarity_auto_accept=True,
                          rarity_confidence=rarity_confidence, set_code_confidence=print_score,
                          frame_count=max(1, len(proof["inliers"])), edition=edition,
                          edition_confidence=edition_score, overall_confidence=confidence))


def _aligned_scores(reading, catalog, cid, code, allow_zero=False):
    """Retries improve legibility but never constitute independent votes."""
    digit, edition, serial, labels = reading
    serial_score = max((s for w, s in serial if w == f"{cid:08}"), default=0.)
    phrase = max((s for w, s in edition if re.fullmatch(r"(?:1|1ST|ST|S)?EDITION", w)), default=0.)
    marker = max((s for w, s in digit if w in ("1", "1ST")), default=0.)
    strength = max((s for w, s in labels if w == code), default=0.)
    # Native OCR already read the literal catalog code. A second reader can
    # corroborate its numeric suffix with O only when that spelling is absent
    # across all catalog owners. Never convert a prefix or language marker.
    alias = code[:-3] + "O" + code[-2:] if allow_zero and code[-3] == "0" else None
    alias_score = max((s for w, s in labels if w == alias), default=0.)
    if alias_score and catalog.prints.get(alias):
        return
    if (serial_score < .95 or (strength < .85 and alias_score < .8)
            or not (phrase >= .95 or marker >= .95 and phrase >= .7)
            or any(w.isdecimal() and len(w) == 8 and int(w) != cid and s >= .8 for w, s in serial)
            or any(re.search(r"LIMIT|2ND|AUFLAGE", w) and s > .5 for w, s in digit + edition)):
        return
    for word, score in labels:
        clean = _clean_veto(word)
        if score < .45 or clean == code:
            continue
        if catalog.prints.get(clean):
            return
        if word == alias:
            continue
        if clean not in catalog.prints and (code.endswith(clean) or (
                code[-3] == "0" and clean == code[:-3] + "O" + code[-2:] and score < strength)):
            continue
        if CODE.fullmatch(clean) or re.fullmatch(r"[A-Z0-9]{2,6}[A-Z]{2}[0-9]{2,4}", clean):
            return
    return max(strength, alias_score), max(marker, phrase)


def edition_conflict(*exposures):
    """Native OCR can split an edition label across lines, including on the prior."""
    return any(re.search(r"(?:LIMITED|UNLIMITED|2ND)\s*EDITION|AUFLAGE", " ".join(zone).upper())
               for zones in exposures if zones for zone in zones)


def review_edition(evidence, zones, extra, cid):
    """Retain a printed first-edition footer for confirmation, never an absence of ink."""
    if (not cid or not zones or evidence.primary_passcodes != {cid}
            or evidence.signals["passcode"] != {cid}
            or re.search(r"(?:UN)?LIMITED\s*EDITION|2ND\s*EDITION",
                         " ".join(line for view in (zones, extra) if view for zone in view
                                  for line in zone).upper())):
        return None
    pattern = rf"{cid:08}\s+(?:(?:1(?:ST)?\s*)?EDITION|1\s*\.?\s*AUFLAGE)"
    if any(re.fullmatch(pattern, line.strip(), re.I) for zone in zones for line in zone):
        return "1st Edition"


def verify_ranked(report, evidence, frames, zones, scanner, images_dir):
    """An identity shortlist never replaces independent, foreground printing evidence."""
    match = report.get("match_result") or {}
    detail = match.get("hybrid") or {}
    cid = (match.get("suggestion") or {}).get("card_id")
    code = detail.get("ranked_print")
    if (not cid or not code or not _EN.fullmatch(code) or not zones
            or not detail.get("ranked_print_auto") or report.get("capture_review")
            or report.get("incomplete_index") or evidence.model or evidence.frames != len(frames)
            or evidence.needs_local_review() or evidence.primary_passcodes != {cid}):
        return
    # Bind Edition to the printed serial, not to an effect or another card.
    # A missing superscript is fine. Limited and other prefixes are not.
    lines = [text.upper().strip() for zone in zones for text in zone]
    footer = rf"{cid:08}\s+(?:1(?:ST)?\s*)?EDITION"
    if (not any(re.fullmatch(footer, text) for text in lines)
            or edition_conflict(zones) or code not in lines):
        return
    catalog = evidence.catalog
    variants = catalog.prints.get(code, ())
    if len(variants) != 1:
        return
    owner, rarity, image, variant = next(iter(variants))
    if owner != cid or not concrete_rarity(rarity) or not image or not variant:
        return
    import cv2

    path = Path(images_dir) / f"{image}.jpg"
    reference = cv2.imread(str(path)) if path.is_file() else None
    if reference is None:
        return
    scanner.get_doctr(local_only=True)
    inliers, strengths, editions = [], [], []
    consistent = (not detail.get("conflict")
                  and (evidence.codes | evidence._prior_codes) <= {code, code[:-3] + "O" + code[-2:]})
    for frame in frames:
        aligned = _aligned(frame, reference)
        if not aligned or aligned[1] < 30 or not all(_visible(aligned[0], k) for k in _REGIONS):
            return
        reading = _read(aligned[0], scanner.doctr_model.reco_predictor, True, wide=True)
        # A fuzzy heading needs a literal projected reading alongside the alias.
        literal = any(w == code and s >= .45 for w, s in reading[3])
        allow_zero = consistent and (evidence.signals["title"] == {cid}
                                     or (literal and evidence.signals["similar title"] == {cid}))
        scores = _aligned_scores(reading, catalog, cid, code, allow_zero)
        if not scores:
            return
        inliers.append(aligned[1])
        strengths.append(scores[0])
        editions.append(scores[1])
    proof = dict(code_source="read", rarity_source="catalog", inliers=inliers)
    _accept(report, catalog, cid, (code, rarity, image, variant, "read"), proof,
            min(editions), min(strengths), 1.)


def prefill_review(report, evidence):
    """Offer one editable catalog row without treating a missing code as read."""
    if evidence.needs_local_review():
        return
    match = report.get("match_result") or {}
    detail = match.get("hybrid") or {}
    suggestion = match.get("suggestion") or {}
    cid = suggestion.get("card_id")
    if (not cid or detail.get("conflict", True) or detail.get("finish") or evidence.model
            or evidence.supported_ids() != {cid} or report.get("incomplete_index")
            or not (evidence.headings == {cid} or evidence.signals["similar title"] == {cid})):
        return
    catalog = evidence.catalog
    code = suggestion.get("set_code")
    source = "Partial code · catalog completion" if detail.get("catalog_source") == "partial" else "Read code"
    if not code and not (evidence.codes or evidence._prior_codes) and len(catalog.codes_by_card[cid]) == 1:
        code = next(iter(catalog.codes_by_card[cid]))
        source = "Code not read · only local printing"
    language = report.get("language_analysis") or {}
    if (not code or len(catalog.prints.get(code, ())) != 1 or detail.get("print_unresolved")
            or language.get("confidence", 0) >= .9 and not code.partition("-")[2].startswith(
                str(language.get("language", "")).upper())):
        return
    owner, rarity, image, variant = next(iter(catalog.prints[code]))
    if owner != cid or not concrete_rarity(rarity) or not image or not variant:
        return
    read = report.get("best_ocr")
    if any(v and v != code for v in (getattr(read, "set_id", None), report.get("strip_code"))):
        return
    # Keep catalog-only suggestions out of observed codes and collection defaults.
    row = dict(set_code=code, rarity=rarity, image_id=image, variant_id=variant)
    detail["finish"] = dict(card_id=cid, set_code=code, catalog_prefill=True, printings=[row],
                            signals=[source, f"Catalog rarity {rarity}"], suggested=[],
                            reason="Check the prefilled printing, then choose language and edition.")


def _glyph_alias(code, other):
    if len(code) != len(other) or code.partition("-")[2][:2] != other.partition("-")[2][:2]:
        return False
    differences = [(a, b) for a, b in zip(code, other) if a != b]
    return len(differences) == 1 and "".join(differences[0]) in ("O0", "0O", "1I", "I1", "5S", "S5")


def read_single(report, evidence, frame, scanner, images_dir):
    """Retry one unreadable strip for review only, including alternate rarities."""
    from src.services.scanner.finish_evidence import _align, finish_review

    match = report.get("match_result") or {}
    detail = match.get("hybrid") or {}
    suggestion = match.get("suggestion") or {}
    cid = suggestion.get("card_id")
    if (not cid or detail.get("conflict", True) or evidence.model or suggestion.get("set_code")
            or evidence.supported_ids() - {cid} or report.get("capture_review")):
        return
    catalog = evidence.catalog
    images = {image for code in catalog.codes_by_card[cid]
              for owner, _, image, _ in catalog.prints[code] if owner == cid}
    if len(images) != 1 or not all(images):
        return
    path = Path(images_dir) / f"{next(iter(images))}.jpg"
    if not path.is_file():
        return
    import cv2
    import numpy as np

    # Photo edges and titles may be cropped. Only this review path can
    # project the strip when the artwork is visible but a corner is missing.
    aligned = _align(frame, path, cv2, np)
    if aligned is None:
        return
    card = cv2.resize(aligned, (1000, 1458))
    _, _, digits, labels = _read(card, scanner.doctr_model.reco_predictor)
    if any(w.isdecimal() and len(w) == 8 and score >= .85 and int(w) != cid for w, score in digits):
        detail["conflict"] = True
        return
    raw_codes = {code for code in (getattr(report.get("best_ocr"), "set_id", None),
                                   report.get("strip_code")) if code}
    observed = set(evidence.codes) | raw_codes
    for word, confidence in labels:
        if confidence < .45:
            continue
        if CODE.fullmatch(word):
            observed.add(word)
        else:
            unseparated = re.fullmatch(r"([A-Z0-9]{2,6}?)(EN|DE|FR|IT|JP|PT|KR|ES|SP|G|F|I|S|P)([0-9]{3})", word)
            if unseparated:
                observed.add(f"{unseparated[1]}-{unseparated[2]}{unseparated[3]}")
    if not observed:
        return
    detail["codes"] = sorted(observed)[:3]
    # Require an exact read. Only an uncatalogued glyph confusion can
    # coexist with it. Never convert a region or repair a missing digit.
    exact = observed.intersection(catalog.codes_by_card[cid])
    if not exact and len(observed) == 1:
        # Keep an independently repeated raw German code visible for
        # review without substituting an English printing or its rarity.
        raw = next(iter(observed))
        equivalent = catalog.prints.get(raw.replace("-DE", "-EN"), ())
        if (re.fullmatch(r"[A-Z0-9]{2,6}-DE[0-9]{3}", raw)
                and equivalent and all(owner == cid for owner, *_ in equivalent)
                and raw in evidence.codes and raw not in catalog.prints
                and any(w == raw and s >= .8 for w, s in labels)):
            language = report.get("language_analysis") or {}
            if language.get("confidence", 0) < .9 or language.get("language") == "DE":
                detail["signals"].append("German code read twice · verify uncatalogued printing")
                suggestion["set_code"] = raw
                detail.pop("finish", None)
                return
    if len(exact) != 1:
        detail["print_unresolved"] = True
        return
    code = next(iter(exact))
    for other in observed - exact:
        if other in catalog.prints or other in raw_codes or not _glyph_alias(code, other):
            detail["print_unresolved"] = True
            return
    language = report.get("language_analysis") or {}
    if language.get("confidence", 0) >= .9 and not code.partition("-")[2].startswith(
            str(language.get("language", "")).upper()):
        detail["conflict"] = True
        return
    if not any(w == code and s >= (.45 if code in evidence.codes else .75) for w, s in labels):
        return
    detail["signals"].append("Projected code and local artwork")
    suggestion["set_code"] = code
    detail.pop("finish", None)
    finish_review(match, catalog.prints[code], frame, images_dir)
