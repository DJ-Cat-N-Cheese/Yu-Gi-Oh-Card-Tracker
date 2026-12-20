"""Non-binding finish hints from native camera exposures, never enhanced OCR pixels."""

import logging
from pathlib import Path

logger = logging.getLogger(__name__)


def _align(frame, path, cv, np):
    """Align the local reference art, avoiding table, sleeve and stack edges."""
    reference = cv.imread(str(path))
    if reference is None:
        return None
    scale = min(1., 960 / max(frame.shape[:2]))
    view = cv.resize(frame, None, fx=scale, fy=scale, interpolation=cv.INTER_AREA)
    # Use only the illustrated part of the reference. The same image may
    # exist in several languages and the title or text layout may differ.
    art = cv.resize(reference, (268, 391))[71:277, 32:237]
    sift = cv.SIFT_create(contrastThreshold=.02)
    src, a = sift.detectAndCompute(cv.cvtColor(art, cv.COLOR_BGR2GRAY), None)
    dst, b = sift.detectAndCompute(cv.cvtColor(view, cv.COLOR_BGR2GRAY), None)
    if a is None or b is None or len(b) < 2:
        return None
    matches = [m for m, n in cv.BFMatcher().knnMatch(a, b, k=2) if m.distance < .75 * n.distance]
    if len(matches) < 8:
        return None
    points = np.float32([src[m.queryIdx].pt for m in matches]) + [32, 71]
    camera = np.float32([dst[m.trainIdx].pt for m in matches])
    transform, mask = cv.findHomography(points, camera, cv.RANSAC, 3)
    if transform is None or mask.sum() < 8:
        return None
    inliers = points[mask.ravel() > 0].astype('f')
    if cv.contourArea(cv.convexHull(inliers)) < 205 * 206 * .12:
        return None
    bounds = np.float32([[[0, 0], [268, 0], [268, 391], [0, 391]]])
    corners = cv.perspectiveTransform(bounds, transform)[0] / scale
    lengths = np.linalg.norm(corners - np.roll(corners, 1, axis=0), axis=1)
    if not cv.isContourConvex(corners) or min(lengths) < 340 or max(lengths) > 2 * min(lengths):
        return None
    matrix = cv.getPerspectiveTransform(corners, bounds[0] * 2.5)
    return cv.warpPerspective(frame, matrix, (670, 978))


def _texture_count(residual, np):
    # Repeating fine lines concentrate energy in a narrow spatial frequency
    # band, unlike broad painted edges. Window each tile to reduce edge leakage.
    blocks = residual.reshape(12, 40, 12, 40).transpose(0, 2, 1, 3).reshape(-1, 40, 40)
    window = np.hanning(40)
    spectrum = abs(np.fft.fft2(blocks * np.outer(window, window))) ** 2
    freq = np.fft.fftfreq(40) * 40
    radius = np.hypot(freq[:, None], freq)
    band = spectrum[:, (radius >= 5) & (radius <= 13)]
    peaks = band.max(axis=1) / np.maximum(1, spectrum.sum(axis=(1, 2)))
    return int(np.count_nonzero(peaks > .08))


def _measure(card, cv, np):
    art = card[193:673, 98:578]
    # A bounded, shared linear exposure correction preserves hue, unlike
    # white-balancing each channel or stretching individual tiles. Require
    # all three channels to reach the same highlight level before boosting.
    peaks = np.percentile(art, 99.95, axis=(0, 1))
    if 80 <= peaks.min() and peaks.max() < 245 and peaks.max() - peaks.min() < 5:
        card = cv.convertScaleAbs(card, alpha=255 / peaks.max())
        art = card[193:673, 98:578]
    title = card[41:103, 58:473].astype('f')
    gray = cv.cvtColor(art, cv.COLOR_BGR2GRAY).astype('f')
    name = cv.cvtColor(title, cv.COLOR_BGR2GRAY)
    white = (art.min(axis=2) > 239).mean()
    if gray.mean() < 37 or white > .045 or (gray == 0).mean() > .15:
        return "Dark, clipped or reflective artwork. Change the lighting.", [], []
    residual = gray - cv.GaussianBlur(gray, (0, 0), 2)
    inner = residual[8:-8, 8:-8]
    power = max(1., float(np.sum(inner**2)))

    def diagonal(shift):
        # Difference between two diagonal autocorrelations, at two scales.
        left = residual[8+shift:472+shift, 8-shift:472-shift]
        right = residual[8+shift:472+shift, 8+shift:472+shift]
        return float(np.sum(inner * (left-right))) / power

    b, g, r = title.transpose(2, 0, 1)
    ink = abs(name - cv.GaussianBlur(name, (0, 0), 6)) > 23
    # Require color contrast with the surrounding frame. Ordinary black
    # lettering on an orange monster frame also has a warm edge halo.
    relative = (r-b) - cv.GaussianBlur(r-b, (0, 0), 6)
    warm = ((r-g > 10) & (g-b > 8) & (r-b > 33) & ink).mean() > .035 and (
        (relative > 14) & ink & (r-b > 33)).mean() > .045
    highlights = (residual > 50).mean()
    # Isolated printed edges have a strong short-lag response which
    # quickly fades. Repeated foil dashes must also survive at longer lags.
    if (highlights > .004 and white > .0002
            and diagonal(4) > max(.04, .25 * diagonal(2)) and diagonal(8) > .025):
        # A dark border tells us nothing about the extent of the foil.
        # Compare equally exposed side strips before narrowing the family.
        for border in (card[193:673, 15:60], card[193:673, 610:655]):
            side = cv.cvtColor(border, cv.COLOR_BGR2GRAY).astype('f')
            glints = side - cv.GaussianBlur(side, (0, 0), 2)
            if (highlights > .01 and side.mean() > max(135, gray.mean())
                    and (side > 239).mean() < .02 and (glints > 50).mean() < .0005):
                return ("Check whether tilting reveals foil outside the artwork.",
                        ["Diagonal foil sparkles", "Much smoother lit border"], ["Secret Rare"])
        return ("Check if the diagonal pattern continues onto the frame.",
                ["Diagonal foil sparkles"], ["Secret Rare", "Platinum Secret Rare"])
    if warm and white > .001 and (name == 0).mean() < .08:
        texture = _texture_count(residual, np)
        if 3 <= texture < 100:
            return ("Check for raised lines in the artwork.",
                    ["Warm lettering", "Fine repeating texture"], ["Ultimate Rare"])
        if texture == 0 and highlights < .006 and white > .003:
            return ("Tilt to check for texture hidden by the light.",
                    ["Warm lettering", "Smooth artwork highlight"], ["Ultra Rare"])
    return "No distinctive finish visible. Tilt under diffuse light.", [], []


def assess_finish(frame, rarities, *, image_id, images_dir="data/images"):
    """Suggest only supported exact catalog labels. No fetch, training or persisted images."""
    options = sorted(set(rarities))
    result = dict(signals=[], suggested=[], reason="No reliable local art alignment.")
    if not isinstance(image_id, int) or frame is None:
        return result
    if set(options) <= {"Common", "Short Print", "Super Short Print"}:
        result["reason"] = "Print frequency cannot be identified from surface appearance."
        return result
    try:
        import cv2
        import numpy as np

        for suffix in ("", "_high"):
            path = Path(images_dir) / f"{image_id}{suffix}.jpg"
            if path.is_file():
                card = _align(frame, path, cv2, np)
                if card is None:
                    continue
                reason, signals, ranking = _measure(card, cv2, np)
                return dict(signals=signals, suggested=[label for r in ranking for label in options
                                                      if label.casefold() == r.casefold()], reason=reason)
    except Exception as exc:
        # A missing optional CV backend must not discard the recognition.
        logger.debug("Finish hints unavailable (%s)", type(exc).__name__)
    return result


def concrete_rarity(label):
    return str(label or "").strip().lower() not in {"", "unknown", "none", "?", "tbd", "new"}


def catalog_rows(cache, cid, code):
    """Match the actual card and language-specific code across loaded catalogs."""
    return {(card.id, variant.set_rarity, variant.image_id, variant.variant_id)
            for cards in list(cache.values()) for card in cards if card.id == cid
            for variant in card.card_sets or () if variant.set_code.strip().upper() == code}


def current_printings(finish, cache):
    """Fill saved placeholders only for an unchanged, unambiguous variant and artwork.

    Never mutate the saved evidence or reinterpret a concrete finish.
    """
    cid = finish.get("card_id")
    rows = []
    for row in finish.get("printings", ()):
        image, variant = row.get("image_id"), row.get("variant_id")
        if cid and image and variant and not concrete_rarity(row.get("rarity")):
            matches = {rarity for _, rarity, art, vid in catalog_rows(cache, cid, row["set_code"])
                       if (art, vid) == (image, variant) and concrete_rarity(rarity)}
            if len(matches) == 1:
                row = dict(row, rarity=next(iter(matches)))
        rows.append(row)
    return rows


def finish_review(match, variants, frame, images_dir):
    """Freeze real variant tuples together. Neither votes nor art IDs are interchangeable."""
    identity = match["suggestion"]
    cid, code = identity["card_id"], identity["set_code"]
    rows = {(label or "Unknown", image, variant) for card, label, image, variant in variants if card == cid}
    if not rows or (len(rows) == 1 and concrete_rarity(next(iter(rows))[0])):
        return
    printings = [dict(set_code=code, rarity=label, image_id=image, variant_id=variant)
                 for label, image, variant in sorted(rows, key=lambda row: tuple(map(str, row)))]
    rarities = sorted({row[0] for row in rows if concrete_rarity(row[0])})
    images = {row[1] for row in rows}
    hint = dict(reason="Check the exact artwork and printing.", signals=[], suggested=[])
    if not rarities:
        hint["reason"] = "Catalog rarity missing. Enter the printed rarity manually."
    if len(rarities) > 1 and len(images) == 1 and all(concrete_rarity(row[0]) for row in rows):
        hint = assess_finish(frame, rarities, image_id=next(iter(images)), images_dir=images_dir)
    match["hybrid"]["finish"] = dict(**hint, card_id=cid, set_code=code, printings=printings)
    match["rarity_candidates"] = rarities


def finish_for_manual_codes(catalog, cid, frame, images_dir):
    """Measure once for an identified, single-art card whose code was unreadable.

    Preserve the local choices across review reloads. No code is selected,
    and no ranked finish is displayed until the operator supplies that code.
    """
    codes = catalog.codes_by_card.get(cid, ())
    if not codes or len(codes) > 40:
        return None
    rows = [dict(set_code=code, rarity=label or "Unknown", image_id=image, variant_id=variant)
            for code in codes for card, label, image, variant in catalog.prints[code] if card == cid]
    images = {row["image_id"] for row in rows}
    if len(images) != 1 or None in images or len(rows) == len(codes):
        return None
    labels = {row["rarity"] for row in rows if concrete_rarity(row["rarity"])}
    if len(labels) < 2:
        return None
    hint = assess_finish(frame, labels, image_id=next(iter(images)), images_dir=images_dir)
    rows.sort(key=lambda row: (row["set_code"], row["rarity"], str(row["variant_id"])))
    return dict(card_id=cid, set_code=None, printings=rows, surface=hint, suggested=[])


def for_code(finish, cid, code):
    """Project a stored surface observation only onto the explicit exact printing group."""
    if not finish or finish["card_id"] != cid or not code:
        return None
    if finish["set_code"]:
        return finish if finish["set_code"] == code else None
    rows = [row for row in finish["printings"] if row["set_code"] == code]
    labels = {row["rarity"] for row in rows if concrete_rarity(row["rarity"])}
    if len(labels) < 2 or not all(concrete_rarity(row["rarity"]) for row in rows):
        return None
    hint = finish["surface"]
    return dict(card_id=cid, set_code=code, printings=rows, reason=hint["reason"],
                signals=hint["signals"], suggested=[r for r in hint["suggested"] if r in labels])


def _moving_border_glints(cards, cv, np):
    """Look for fine reflections on *both* rails of registered card faces.

    Ignore wide glare and static printed lines. Require changing highlights in
    both temporal directions so a uniform exposure increase cannot qualify.
    """
    def activity(roi):
        a, b = [cv.cvtColor(card[roi], cv.COLOR_BGR2GRAY).astype("float32") for card in cards]
        if min(a.mean(), b.mean()) < 35 or max((a == 0).mean(), (b == 0).mean()) > .1:
            return 0
        fractions = []
        for image, other in ((a, b), (b, a)):
            fine = image - cv.GaussianBlur(image, (0, 0), 2)
            if (fine > 28).mean() < .001:
                return 0
            # A one-pixel registration error moves sleeve seams and printed
            # borders. Search the other exposure locally and exclude long edges.
            nearby = cv.dilate(other, np.ones((3, 3), np.uint8))
            peaks = (fine > 28) & (image > 160) & (image - nearby > 15)
            _, _, stats, _ = cv.connectedComponentsWithStats(peaks.astype(np.uint8))
            spots = stats[1:]
            compact = spots[(spots[:, cv.CC_STAT_WIDTH] <= 12) & (spots[:, cv.CC_STAT_HEIGHT] <= 12)]
            if len(compact) < 3:
                return 0
            fractions.append(compact[:, cv.CC_STAT_AREA].sum() / peaks.size)
        return min(fractions)

    left = activity(np.s_[195:679, 24:56])
    right = activity(np.s_[195:679, 614:646])
    return min(left, right) >= .0005 and max(left, right) >= .002


def _diagonal_surface(cards, cv, np):
    """Confirm repeated diagonal texture outside the art in both exposures.

    A steady card may not move enough to show shifting reflections. Compare
    opposite diagonals at two spacings and require the same orientation in
    the illustration and on both rails. Plain borders give no evidence.
    """
    for card in cards:
        for x0, x1 in ((24, 56), (614, 646), (98, 578)):
            image = cv.cvtColor(card[195:679, x0:x1], cv.COLOR_BGR2GRAY).astype("float32")
            fine = image - cv.GaussianBlur(image, (0, 0), 2)
            if (fine > 28).mean() < .001:
                return False
            middle = fine[9:-9, 9:-9]
            power = max(1., float(np.sum(middle ** 2)))
            for d in (4, 8):
                left = fine[9+d:d-9, 9-d:-9-d]
                right = fine[9+d:d-9, 9+d:d-9]
                if np.sum(middle * (left - right)) / power < .04:
                    return False
    return True


def compare_finish(match, frame, prior, images_dir):
    """Narrow a review shortlist only. Never assign a variant from reflections."""
    detail = match.get("hybrid") or {}
    finish = detail.get("finish") or {}
    identity = match.get("suggestion") or {}
    code = identity.get("set_code")
    if (match.get("auto_accept") or prior is None or not code or detail.get("localized")
            or finish.get("set_code") != code or finish.get("card_id") != identity.get("card_id")):
        return
    rows = finish.get("printings", ())
    images = {row["image_id"] for row in rows}
    labels = {row["rarity"] for row in rows if row["set_code"] == code}
    if len(images) != 1 or None in images or len(labels) < 2 or not all(map(concrete_rarity, labels)):
        return
    # Surface coverage cannot resolve the different full-card foil patterns.
    families = {"quarter century secret rare", "platinum secret rare", "starlight rare"}
    candidates = sorted(label for label in labels if label.casefold() in families)
    if not candidates or len(candidates) == len(labels):
        return
    import cv2
    import numpy as np

    image = images.pop()
    if not isinstance(image, int):
        return
    for suffix in ("", "_high"):
        path = Path(images_dir) / f"{image}{suffix}.jpg"
        if not path.is_file():
            continue
        cards = [_align(sample, path, cv2, np) for sample in (frame, prior)]
        if any(card is None for card in cards):
            continue
        if _diagonal_surface(cards, cv2, np):
            signal = "Diagonal texture across artwork and both borders in both frames"
            candidates = [label for label in candidates if label.casefold() == "platinum secret rare"]
        elif _moving_border_glints(cards, cv2, np):
            signal = "Changing reflections on both card borders"
        else:
            return
        finish["signals"].append(signal)
        single = set(finish.get("suggested") or ())
        if not candidates or (single and single.isdisjoint(candidates)):
            finish.update(suggested=[], reason="Conflicting foil cues. Check the finish in person.")
        else:
            finish.update(suggested=candidates, reason="Check the foil pattern beyond the artwork.")
        return
