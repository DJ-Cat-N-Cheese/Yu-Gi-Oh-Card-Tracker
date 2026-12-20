"""Read the print line relative to the photographed border, independent of card detection."""
import re

from src.services.scanner import hybrid
from src.services.scanner.camera_read import aligned_headings
from src.services.scanner.finish_evidence import finish_review

_TOKEN = re.compile(r"([A-Z0-9]{2,6}?)-?(EN|DE|IT|FR|SP|PT|ES|JP|KR)([A-Z0-9]{1,3})")
_DIGITS = str.maketrans("OISZDB", "015208")


def _strips(frame):
    import cv2
    import numpy as np

    h, w = frame.shape[:2]
    a = int(.48 * h)
    top = cv2.cvtColor(frame[a:int(.83 * h)], cv2.COLOR_BGR2GRAY)
    lines = cv2.createLineSegmentDetector(0).detect(top)[0]
    if lines is None:
        return
    edges = []
    for x, y, z, t in lines[:, 0]:
        if x > z:
            x, y, z, t = z, t, x, y
        if z - x < .28 * w or z < .55 * w or abs(t - y) > .35 * (z - x):
            continue
        edges.append((x, y + a, z, t + a, z - x))

    # Prefer the top of the effect box to the stats/footer separators.
    # Measure distance at a common x so parallel edges do not get two votes.
    used = []
    for x, y, z, t, span in sorted(edges, key=lambda r: (r[3] > .73 * h, -r[-1])):
        slope = (t - y) / span
        mid = t + slope * (.72 * w - z)
        if any(abs(mid - old) < .022 * w for old in used):
            continue
        used.append(mid)
        scale = w / 1080
        transform = np.array([[scale, -slope * scale, z - (260 - 80 * slope) * scale],
                              [slope * scale, scale, t - (80 + 260 * slope) * scale]])
        yield cv2.warpAffine(frame, transform, (280, 160), flags=cv2.INTER_LINEAR | cv2.WARP_INVERSE_MAP)
        if len(used) == 3:
            return


def _tokens(frame, recognize, proof=None):
    """Batch filters of each line as one exposure, retaining only literal OCR tokens."""
    import cv2
    import numpy as np

    tiles, words = [], []
    for strip in _strips(frame):
        gray = cv2.cvtColor(strip, cv2.COLOR_BGR2GRAY).astype("float32")
        bands = []
        for image, sigma, gain, level in ((gray, 5, 250, 142), (strip[:, :, 2].astype("float32"), 4, 295, 155)):
            crop = image[17:100]
            smooth = cv2.GaussianBlur(crop, (0, 0), sigma)
            bands.append((crop - smooth) / (smooth + 12) * gain + level)
        tiles.append(np.vstack(bands))
        # Link arrows shift the print left of the usual position.
        for x, y in ((4, 53), (66, 53), (85, 53), (66, 69), (85, 69)):
            crop = gray[y-14:y+14, x:x+182]
            for image in (crop, crop - cv2.GaussianBlur(crop, (0, 0), 4)):
                low, high = np.percentile(image, (1, 99))
                value = np.clip((image - low) * 255 / max(1, high - low), 0, 255).astype("uint8")
                words.append(cv2.cvtColor(value, cv2.COLOR_GRAY2RGB))
    if not tiles:
        return {}
    labels = list(recognize(words))
    if getattr(hybrid.vision, "status", None) == "ready":
        while len(tiles) < 3:
            tiles.append(np.full_like(tiles[0], 255))
        board = cv2.resize(np.clip(np.vstack(tiles), 0, 255).astype("uint8"), None,
                           fx=2, fy=2, interpolation=cv2.INTER_CUBIC)
        zones = hybrid.vision.read(cv2.cvtColor(board, cv2.COLOR_GRAY2BGR))
        if zones:
            if proof is not None and not hybrid.vision.used_fast:
                proof.extend((word.upper().replace(" ", ""), None) for word in zones[0])
                proof.extend((word.upper(), float(score)) for word, score in labels)
            # Vision does not expose a confidence score. Treat its text
            # as a review candidate, never a measured probability.
            labels.extend((word, None) for word in zones[0])
    tokens = {}
    for word, score in labels:
        match = _TOKEN.fullmatch(word.upper().replace(" ", "").strip(".,:"))
        if match and (score is None or score >= .4):
            family, language, number = match.groups()
            token = f"{family}-{language}{number}"
            if score is None or (tokens.get(token, 0) is not None and score > tokens.get(token, 0)):
                tokens[token] = score
    return tokens


def _compatible(token, code):
    if "-" not in token or "-" not in code or not _TOKEN.fullmatch(token) or not _TOKEN.fullmatch(code):
        return False
    family, region = token.split("-")
    target, suffix = code.split("-")
    return (family.translate(_DIGITS) == target.translate(_DIGITS) and region[:2] == suffix[:2]
            and suffix[2:].startswith(region[2:].translate(_DIGITS)))


def _resolved_print(catalog, cid, tokens):
    """Match only the candidate identity. Repeated filters never break ties."""
    return {code for code in catalog.codes_by_card[cid]
            if any(_compatible(t, code) for t in tokens)}


def _exact_variant(tokens, catalog):
    return set(tokens).intersection(catalog.prints)


def _other_region(tokens):
    return any(re.fullmatch(r"[A-Z0-9]{2,6}-(?:DE|FR|IT|PT|SP|ES|JP|KR)[0-9OISZ]{3}", t) for t in tokens)


def _conflict(code, words, catalog):
    """Reject real alternatives and contradictory digits even outside the catalog."""
    for word in words:
        match = _TOKEN.fullmatch(word)
        if not match:
            continue
        token = f"{match[1]}-{match[2]}{match[3]}"
        if (token in catalog.prints and token != code or _other_region([token])
                or token[:-3] == code[:-3] and match[3].isdigit() and token != code):
            return True
    return False


def _recover_unreadable_title(evidence, frame, prior, tokens, images_dir):
    """A damaged numeric suffix can shortlist illustrations, never supply a print."""
    candidates = set()
    for word, score in tokens.items():
        match = _TOKEN.fullmatch(word)
        if not match or (score is not None and score < .55) or match[2] != "EN" or len(match[3]) != 3:
            continue
        digits = match[3].translate(_DIGITS).replace("T", "1")
        key = f"{match[1]}-EN{digits}"
        candidates.update(v[0] for v in evidence.catalog.prints.get(key, ()))
    if not candidates or len(candidates) > 3 or prior is None:
        return None
    ids = aligned_headings(frame, evidence.catalog, images_dir, candidates)
    if len(ids) == 1 and aligned_headings(prior, evidence.catalog, images_dir, candidates) == ids:
        return ids.pop()
    return None


def review(report, evidence, frame, prior, scanner, images_dir):
    """Propose a printing for review. Never authorize a write from a repaired token."""
    match = report.get("match_result") or {}
    suggestion = match.get("suggestion") or {}
    detail = match.get("hybrid") or {}
    h, w = frame.shape[:2]
    if (match.get("auto_accept") or suggestion.get("set_code") or h < 960 or w >= h
            or evidence.model or report.get("incomplete_index") or evidence.needs_local_review()
            or detail.get("localized")):
        return
    recognize = scanner.doctr_model.reco_predictor
    catalog = evidence.catalog
    tokens = _tokens(frame, recognize)
    if not tokens or _other_region(tokens) or (detail.get("print_unresolved") and not detail.get("projected_words")):
        return
    seen = set(tokens) | evidence.codes
    exact = _exact_variant(seen, catalog)
    cid = suggestion.get("card_id")
    title = (evidence.headings | evidence.signals["title"] | evidence.signals["similar title"]
             | evidence.signals["stats + effect"])
    signals = []
    code = None
    if len(exact) == 1:
        code = next(iter(exact))
        owners = {row[0] for row in catalog.prints[code]}
        if len(owners) != 1:
            return
        owner = owners.pop()
        if evidence.signals["title"] - {owner} and cid == owner:
            return
        if cid != owner or title != {owner}:
            candidates = title | {owner}
            if cid:
                candidates.add(cid)
            if aligned_headings(frame, catalog, images_dir, candidates) != {owner}:
                return
            if cid and cid != owner:
                if prior is None or aligned_headings(prior, catalog, images_dir, candidates) != {owner}:
                    return
            signals.append("Foreground artwork")
        cid = owner
    elif not exact and cid and title == {cid}:
        possible = _resolved_print(catalog, cid, tokens)
        if len(possible) == 1:
            code = possible.pop()
        elif len(evidence.codes) == 1:
            raw = next(iter(evidence.codes))
            if (tokens.get(raw, 0) is None or tokens.get(raw, 0) >= .9) and hybrid.CODE.fullmatch(raw):
                detail.setdefault("signals", []).append(f"Read {raw} · absent from local catalog")
            return
    elif not exact and not cid and not evidence.supported_ids():
        cid = _recover_unreadable_title(evidence, frame, prior, tokens, images_dir)
        if cid:
            signals.append("Print fragment and artwork on both frames")
    if not cid or (not code and not signals) or evidence.signals["passcode"] - {cid}:
        return
    if code:
        primary = {v for v in (getattr(report.get("best_ocr"), "set_id", None), report.get("strip_code")) if v}
        observed = seen | evidence._prior_codes | set(detail.get("projected_words", ()))
        if primary - {code} or _conflict(code, observed, catalog):
            return
        support = {t for t in tokens if _compatible(t, code)}
        if not support:
            # One exposure may retain the family and another the digits. Require
            # an already observed exact code, its literal family on the primary
            # print line, and both foreground illustrations before using a second
            # exposure to confirm the full collector number for manual review.
            if (prior is None or evidence.codes != {code} or title - {cid}
                    or not any(t.startswith(code[:-3]) for t in tokens)
                    or any(aligned_headings(sample, catalog, images_dir, {cid}) != {cid}
                           for sample in (frame, prior))):
                return
            other = _tokens(prior, recognize)
            support = {t for t, score in other.items()
                       if len(t) == len(code) and t.replace("O", "0") == code.replace("O", "0")
                       and t.startswith(code[:-3]) and (score is None or score >= .8)}
            # A clipped numeric prefix can still disprove the proposed suffix.
            # Expand common OCR glyphs, reserving looser aliases for scored reads.
            for word in observed | set(other):
                if not word.startswith(code[:-3]):
                    continue
                measured = max(tokens.get(word) or 0, other.get(word) or 0)
                digits = _DIGITS if measured >= .8 else str.maketrans("OIS", "015")
                number = word[len(code) - 3:].translate(digits)
                if number.isdigit() and not code[-3:].startswith(number):
                    return
            if not support or _conflict(code, other, catalog):
                return
            signals.append("Prior print line and foreground artwork on both frames")
        elif code not in tokens or (tokens[code] is not None and tokens[code] < .65):
            if prior is None or any(t.startswith(code[:-3]) and t not in support
                                   and t[-2:].isdigit() and (tokens[t] is None or tokens[t] >= .85) for t in tokens):
                return
            other = _tokens(prior, recognize)
            if (_conflict(code, other, catalog)
                    or not any(_compatible(t, code) for t in other)):
                return
            signals.append("Print fragments on both frames")
    if not match.get("hybrid") or suggestion.get("card_id") != cid:
        report["match_result"] = {}
        hybrid.require_review(report, abstain=True)
        match = report["match_result"]
    report["no_card_detected"] = False
    match["suggestion"].update(card_id=cid, name=catalog.cards[cid], set_code=code)
    detail = match["hybrid"]
    detail.pop("finish", None)
    detail.update(codes=sorted((support if code else set(tokens)) | evidence.codes), frames=evidence.frames)
    detail["signals"].extend(signals)
    if code:
        detail["catalog_source"] = "partial" if code not in seen else "read"
        source = "Read code" if code in seen else "Partial code · catalog completion"
        detail["signals"].append(source + " · straightened print line")
        finish_review(match, catalog.prints[code], frame, images_dir)


def corroborated_line(frame, scanner, evidence, readings, cid):
    """Retry a missing print only with two independently verified serials.

    A literal native read must agree across both contrast views of the
    primary. Those views count as one source. Require an independent
    recognizer, a unique printing, and no competing catalog token.
    """
    if (evidence.codes or evidence._prior_codes or evidence.headings != {cid}
            or evidence.primary_passcodes != {cid} or evidence.print_conflict
            or len(readings) != 2 or not all(any(w == f"{cid:08}" and score >= .95 for w, score in digits)
                                            for _, _, digits, _ in readings)):
        return None
    proof = []
    tokens = _tokens(frame, scanner.doctr_model.reco_predictor, proof)
    exact = _exact_variant(tokens, evidence.catalog)
    if len(exact) != 1:
        return None
    code = exact.pop()
    if (not re.fullmatch(r"[A-Z0-9]{2,6}-EN[0-9]{3}", code)
            or evidence.catalog.codes_by_card[cid] != {code}):
        return None
    # Bind the loose border crop to the foreground card, even when the
    # same illustration is visible on several copies. Its projected
    # print box must independently contain the entire family and suffix.
    if not any(score >= .65 and word[:-3] == code[:-3] and _compatible(word, code)
               for word, score in readings[0][3]):
        return None
    native = [word for word, score in proof if score is None]
    if native.count(code) < 2:
        return None
    projected = {w for _, _, _, words in readings for w, s in words if s >= .45}
    observed = projected | set(tokens) | {w for w, score in proof if score is None or score >= .45}
    if _conflict(code, observed, evidence.catalog):
        return None
    # Out-of-catalog and compact codes can still be real physical
    # alternatives. Neither may be discarded to authorize an add.
    for word in observed:
        if word in (code, code.replace("-", "")):
            continue
        if word[:-3] == code[:-3] and word[-3:].translate(_DIGITS) == code[-3:]:
            continue
        if re.fullmatch(r"[A-Z0-9]{2,6}-?(?:[A-Z]{1,3}[0-9]{2,4}|[0-9]{3})", word):
            return None
        if re.fullmatch(r"[A-Z0-9]{2,6}-?(?:EN|DE|FR|IT|SP|ES|PT|JP|KR)[0-9OIS]{3}", word):
            number = word[-3:]
            if any(c.isdigit() for c in number) and number.translate(_DIGITS) != code[-3:]:
                return None
    if evidence.title_languages - {"EN"}:
        return None
    # The confidence reported is that of the supporting recognizer, not
    # an invented score for native OCR or for a catalog completion.
    strength = max((s for word, s in proof if s is not None and len(word) == len(code)
                    and word[:-3] == code[:-3] and _compatible(word, code)), default=0.)
    return (code, strength) if strength >= .75 else None
