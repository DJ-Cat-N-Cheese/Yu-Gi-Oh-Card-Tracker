"""Local scanner title index and physical set-code review. No database loads or writes."""
import json
import logging
from pathlib import Path
import re

from src.core.utils import normalize_card_name

logger = logging.getLogger(__name__)
MODERN = {"EN": "EN", "DE": "DE", "FR": "FR", "IT": "IT", "SP": "ES", "PT": "PT"}
LEGACY = {"E": "EN", "G": "DE", "F": "FR", "I": "IT", "S": "ES", "P": "PT"}
PRINT = re.compile(r"([A-Z0-9]{2,6})-(EN|DE|FR|IT|SP|PT|E|G|F|I|S|P|)([0-9]{2,3})")


def language(code):
    match = PRINT.fullmatch(code)
    return (MODERN | LEGACY).get(match[2]) if match else None


def _titles(path):
    """Stream a JSON array with a bounded buffer. Discard each row after extracting its title."""
    decoder = json.JSONDecoder()
    with path.open(encoding="utf-8-sig") as file:
        buf = ""
        state = "start"
        done = False
        while not done:
            chunk = file.read(65536)
            done = not chunk
            buf += chunk
            i = 0
            while i < len(buf):
                if buf[i].isspace():
                    i += 1
                    continue
                if state == "start":
                    if buf[i] != "[":
                        raise ValueError("Expected card array")
                    state = "first"
                elif buf[i] == "]" and state in ("first", "delimiter"):
                    if buf[i+1:].strip() or any(block.strip() for block in iter(lambda: file.read(4096), "")):
                        raise ValueError("Trailing input")
                    return
                elif state == "delimiter":
                    if buf[i] != ",":
                        raise ValueError("Missing card separator")
                    state = "next"
                else:
                    try:
                        row, i = decoder.raw_decode(buf, i)
                    except json.JSONDecodeError:
                        break
                    if not isinstance(row, dict):
                        raise ValueError("Expected card")
                    state = "delimiter"
                    cid, name = row.get("id"), row.get("name")
                    if type(cid) is int and isinstance(name, str) and 0 < len(name) <= 256:
                        yield cid, name
                    continue
                i += 1
            buf = buf[i:]
            if len(buf) > 1024 * 1024:
                raise ValueError("Oversized card record")
    raise ValueError("Incomplete card array")


def catalog_sources(service):
    loaded = tuple((lang, id(cards), len(cards)) for lang, cards in list(service._cards_cache.items()))
    files = []
    try:
        for lang in sorted(set(service.database_languages())):
            if lang in service._cards_cache or not re.fullmatch("[a-z]{2}", lang):
                continue
            path = Path(service._get_db_file(lang))
            try:
                stat = path.stat()
            except OSError:
                continue
            files.append((lang, path, stat.st_mtime_ns, stat.st_size, stat.st_ino))
    except OSError as exc:
        logger.warning("Cannot inspect installed scanner titles (%s)", type(exc).__name__)
    return loaded, tuple(files)


def scanner_catalog(service, existing):
    """Called on the scanner worker. Rebuild only when loaded or installed sources change."""
    from src.services.scanner.hybrid import Catalog

    loaded, files = catalog_sources(service)
    revisions = tuple(id(getattr(service, "_cards_by_id", {}).get(lang)) for lang, *_ in loaded)
    if (existing and existing.sources == loaded and existing.title_files == files
            and getattr(existing, "revisions", None) == revisions):
        return existing
    result = Catalog(service._cards_cache)
    for lang, path, *_ in files:
        try:
            # One title per stable ID. A malformed file cannot leave a partial index.
            titles = {}
            for cid, name in _titles(path):
                if cid in result.cards:
                    titles[cid] = name if cid not in titles else None
            for cid, name in titles.items():
                if name:
                    result.register_title(cid, name, lang)
        except (OSError, ValueError, RecursionError) as exc:
            logger.warning("Skipping invalid %s scanner titles (%s)", lang, type(exc).__name__)
    result.title_files = files
    result.revisions = revisions
    return result


def lookup(catalog, cid, token):
    """Match one exact position, or a uniquely completable final digit, for review.

    Each era has a separate numbering domain. Only the language marker may
    change. Translated reference rows never supply a physical variant ID.
    """
    parsed = PRINT.fullmatch(token)
    if not parsed:
        return None
    prefix, region, number = parsed.groups()
    canonical = "EN" if region in MODERN else "E" if region in LEGACY else ""
    if token in catalog.prints:
        candidates = [token]
    elif len(number) == 3:
        candidates = [f"{prefix}-{canonical}{number}"]
    else:
        if region not in MODERN:
            return None
        endings = {key[-1] for key in catalog.codes_by_card[cid]
                   if key.startswith((token, f"{prefix}-{canonical}{number}"))
                   and len(key) == len(token) + 1 and key[-1].isdigit()}
        candidates = [f"{prefix}-{canonical}{number}{digit}" for digit in endings]
    if len(candidates) != 1:
        return None
    key = candidates[0]
    rows = catalog.prints.get(key, ())
    physical = f"{prefix}-{region}{key.rsplit('-', 1)[1][len(canonical):]}"
    if physical in catalog.prints:
        key, rows = physical, catalog.prints[physical]
    if not rows or any(owner != cid for owner, *_ in rows):
        return None
    return physical, key, rows


def prepare(report, evidence):
    """Clear inferred English fields before attempting optional artwork and OCR checks."""
    match = report["match_result"]
    suggestion = match["suggestion"]
    detail = match["hybrid"]
    suggestion["set_code"] = None
    detail.pop("confirmed_code", None)
    detail.pop("finish", None)
    info = detail["localized"] = {"language": "Unknown"}
    langs = evidence.title_languages
    if len(langs) == 1:
        info["title_language"] = next(iter(langs))
        detail["signals"].append(f"Title in {info['title_language']}")
    codes = evidence.codes | evidence._prior_codes
    languages = {language(code) for code in codes} - {None}
    # An English-only cache cannot tell whether a name is untranslated
    # abroad. Never use an English heading to veto a printed region for
    # which no title catalog is installed.
    if len(languages | langs) > 1 and not (langs == {"EN"} and languages.isdisjoint(evidence.catalog.locales)):
        detail["conflict"] = True
    hint = report.get("language_analysis") or {}
    title_lang = info.get("title_language")
    if (not detail.get("conflict") and title_lang in MODERN.values() and title_lang != "EN"
            and evidence.headings == {suggestion["card_id"]}
            and (hint.get("confidence", 0) < .9 or hint.get("language") == title_lang)):
        info["language"] = title_lang


def review(report, evidence, frame, scanner, images_dir):
    """Check the primary strip against its projected position; auto-accept unambiguous physical cards."""
    from src.services.scanner import catalog_print, finish_evidence
    from src.services.scanner.hybrid import CODE

    match = report.get("match_result") or {}
    detail = match.get("hybrid") or {}
    info = detail.get("localized")
    suggestion = match.get("suggestion") or {}
    cid = suggestion.get("card_id")
    if (not info or not cid or detail.get("conflict") or evidence.model
            or evidence.supported_ids() != {cid} or report.get("incomplete_index")):
        return

    catalog = evidence.catalog
    raw = set(evidence.codes)
    if len(raw) > 1:
        return
    original = next(iter(raw), "")
    if original:
        resolved = lookup(catalog, cid, original)
        if not resolved:
            return
        rows = resolved[2]
    else:
        rows = {r for code in catalog.codes_by_card[cid] for r in catalog.prints[code] if r[0] == cid}
    images = {r[2] for r in rows}
    if len(images) != 1 or not all(images):
        return
    image = next(iter(images))
    path = Path(images_dir) / f"{image}.jpg"
    if not path.is_file():
        return
    import cv2
    import numpy as np

    aligned = finish_evidence._align(frame, path, cv2, np)
    if aligned is None:
        return
    digits_ed, ed_labels, serials, labels = catalog_print._read(
        cv2.resize(aligned, (1000, 1458)), scanner.doctr_model.reco_predictor)
    if any(w.isdecimal() and len(w) == 8 and score >= .85 and int(w) != cid for w, score in serials):
        detail["conflict"] = True
        return
    projected = set()
    for word, score in labels:
        if score < .45:
            continue
        if CODE.fullmatch(word):
            projected.add(word)
        else:
            unseparated = re.fullmatch(r"([A-Z0-9]{2,6}?)(EN|DE|FR|IT|SP|ES|PT|JP|KR|G|F|I|S|P)([0-9]{3})", word)
            if unseparated:
                projected.add(f"{unseparated[1]}-{unseparated[2]}{unseparated[3]}")
    if not original:
        strong = {w for w, s in labels if s >= .9 and PRINT.fullmatch(w)}
        if len(strong) != 1 or evidence.headings != {cid}:
            return
        original = next(iter(strong))
        if not detail.get("codes"):
            detail["codes"] = [original]
    resolution = lookup(catalog, cid, original)
    if not resolution:
        return
    physical, key, rows = resolution
    lang = language(physical)
    if not lang or (evidence.title_languages and evidence.title_languages != {lang}
                    and not (evidence.title_languages == {"EN"} and lang not in catalog.locales)):
        return
    language_hint = report.get("language_analysis") or {}
    if language_hint.get("confidence", 0) >= .9 and language_hint.get("language") != lang:
        return
    partial = physical != original
    if partial and (not evidence.headings or original not in evidence.codes):
        return
    read = report.get("best_ocr")
    other = {v for v in (getattr(read, "set_id", None), report.get("strip_code")) if v}
    if (projected | evidence._prior_codes | other) - {physical, original}:
        detail["conflict"] = True
        return
    if not any(w in (original, physical) and s >= (.9 if partial else .8) for w, s in labels):
        return
    if any(owner != cid or art != image for owner, _, art, _ in rows):
        return
    suggestion["set_code"] = physical
    info.update(language=lang, physical_code=physical, reference_code=key, partial=partial)
    detail["signals"].append("Local artwork and " + ("partial printed code" if partial else "printed code"))
    if physical != key:
        detail["signals"].append(f"Compare rarity with {key} · confirm physical print")
    if any(not finish_evidence.concrete_rarity(r[1]) for r in rows):
        return
    # Never carry a reference variant ID across languages. Duplicate
    # reference rows with indistinguishable labels must not auto-fill.
    options = {(owner, rarity, art, variant if key == physical else None)
               for owner, rarity, art, variant in rows}
    if len(options) != len(rows):
        return
    if len(options) > 1:
        finish_evidence.finish_review(match, options, frame, images_dir)
    else:
        import unicodedata

        _, rarity, art, variant = next(iter(options))
        # Auto-accept unambiguous physical cards in any language when the physical printing
        # exists in the catalog with a single concrete rarity, matching language title,
        # and OCR-verified edition (no conflict, no capture review, no OCR correction).
        def _ascii(text):
            return "".join(c for c in unicodedata.normalize("NFKD", text or "") if not unicodedata.combining(c)).upper()

        _LOCAL_EDITION_KW = {
            "EN": "EDITION", "DE": "AUFLAGE", "FR": "EDITION",
            "IT": "EDIZIONE", "ES": "EDICION", "PT": "EDICAO",
        }
        kw = _LOCAL_EDITION_KW.get(lang)
        ed_norm = [(_ascii(w), s) for w, s in ed_labels]
        dig_norm = [(_ascii(w), s) for w, s in digits_ed]
        roi_ed = _ascii(getattr(read, "roi_1st_ed_text", None) or "")
        ed_analysis = report.get("edition_analysis") or {}
        has_limit = (any("LIMIT" in w and s > .5 for w, s in dig_norm + ed_norm)
                     or "LIMIT" in roi_ed)
        has_second = any(re.search(r"\b2(?:ND|E|A|\.)?", w) and s > .5 for w, s in dig_norm + ed_norm)
        has_first_digit = any(re.fullmatch(r"1(?:ST|ERE|E|A|\.)?", w) and s >= .5 for w, s in dig_norm)
        ed_label, ed_score = None, 0.
        if catalog_print.is_limited_edition_code(physical):
            lim_scores = [s for w, s in ed_norm if "LIMIT" in w or (kw and kw in w)]
            if lim_scores and max(lim_scores) >= .80 and not has_first_digit and not has_second:
                ed_label, ed_score = "Limited Edition", max(lim_scores)
        elif kw:
            best_ed = max((s for w, s in ed_norm if kw in w), default=0.)
            if best_ed >= .85 and has_first_digit and not has_limit and not has_second:
                ed_label, ed_score = "1st Edition", best_ed
        ed_conflict = (ed_analysis.get("accepted") and ed_label
                       and ed_analysis.get("edition") != ed_label
                       and not (ed_analysis.get("edition") == "Unlimited" and ed_analysis.get("ink_ratio") == 0))
        if (physical == key and variant and ed_label and not ed_conflict and not partial
                and not report.get("capture_review") and not evidence.corrections
                and evidence.headings == {cid} and evidence.title_languages == {lang}):
            print_score = max((s for w, s in labels if w == physical), default=.9)
            proof = dict(code_source="localized_read", rarity_source="catalog",
                         lower_card_excluded=False, distinct_placement=False, inliers=[])
            catalog_print._accept(
                report, catalog, cid, (physical, rarity, art, variant, "localized_read"),
                proof, ed_score, print_score, 1., edition=ed_label, language=lang,
            )
            return
        row = dict(set_code=physical, rarity=rarity, image_id=art, variant_id=variant)
        detail["finish"] = dict(card_id=cid, set_code=physical, catalog_prefill=True, printings=[row],
                                suggested=[], signals=[f"Catalog rarity from {key}"],
                                reason="Check the physical print, rarity, language and edition.")
