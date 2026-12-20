"""Cross-check camera evidence against the local catalog. Only the classic
pipeline can authorize an add. This module can veto it, never promote it.
"""
from collections import Counter, defaultdict
from difflib import SequenceMatcher
import re

try:
    from rapidfuzz import fuzz, process
except ImportError:
    process = None

from src.core.utils import normalize_card_name
from src.services.scanner.local_readers import vision, qwen_read

CODE = re.compile(r"\b[A-Z0-9]{2,6}-[A-Z]{1,3}[0-9]{2,4}\b")
LANGS = {"DE", "EN", "FR", "IT", "ES", "PT", "JP", "KR"}


def _words(text):
    return set(re.findall(r"[A-Z]{5,}", text.upper()))


class Catalog:
    def __init__(self, cache):
        self.sources = tuple((lang, id(cards), len(cards)) for lang, cards in cache.items())
        self.names = defaultdict(set)
        self.prints = defaultdict(set)
        self.cards = {}
        self.words = defaultdict(set)
        for group in list(cache.values()):
            for card in group:
                self.cards.setdefault(card.id, card.name)
                self.names[normalize_card_name(card.name)].add(card.id)
                for variant in card.card_sets or ():
                    self.prints[variant.set_code.upper()].add(
                        (card.id, variant.set_rarity, variant.image_id, variant.variant_id))
                for word in _words(card.desc or ""):
                    self.words[word].add(card.id)

        # Small local shortlist for installations without RapidFuzz.
        self.trigrams = defaultdict(list)
        if not process:
            for title in self.names:
                for key in set(zip(title, title[1:], title[2:])):
                    self.trigrams[key].append(title)

    def approximate(self, title):
        if process:
            for key, score, _ in process.extract(title, self.names.keys(), scorer=fuzz.ratio,
                                                  score_cutoff=74, limit=4):
                yield key, score
            return
        matches = Counter()
        for key in sorted(set(zip(title, title[1:], title[2:]))):
            matches.update(self.trigrams.get(key, ()))
        for key, _ in matches.most_common(12):
            score = 100 * SequenceMatcher(None, key, title).ratio()
            if score >= 74:
                yield key, score

    def collect(self, zones):
        lines, strip = zones
        text = " ".join(lines + strip)
        title = normalize_card_name(lines[0]) if lines else ""
        codes = set(CODE.findall(text.upper()))
        digits = {int(p) for p in re.findall(r"\b[0-9]{8}\b", text) if int(p) in self.cards}
        evidence = {"title": set(self.names.get(title, ())) if len(title) >= 5 else set(),
                    "passcode": digits,
                    "code": {v[0] for code in codes for v in self.prints.get(code, ())}}
        scores = Counter()
        for source, ids in evidence.items():
            for cid in sorted(ids):
                scores[cid] += {"title": 100, "passcode": 105, "code": 125}[source]
        if 5 <= len(title) <= 62 and not evidence["title"]:
            for key, score in self.approximate(title):
                for cid in self.names[key]:
                    scores[cid] += score * .8
        for word in sorted(_words(text)):
            ids = self.words.get(word, ())
            if 0 < len(ids) <= 35:
                for cid in sorted(ids):
                    scores[cid] += min(15, 35 / len(ids))
        return evidence, codes, scores


def enhance(frame):
    """Preserve aspect ratio and use original pixels for all non-OCR decisions."""
    import cv2
    import numpy as np
    sample = frame[::8, ::8]
    if np.percentile(sample, 85) > 130:
        return frame
    low, high = np.percentile(sample, (1, 99.5))
    if high - low < 16:
        return frame
    lut = (255 * np.clip((np.arange(256) - low) / (high - low), 0, 1) ** .8).astype("uint8")
    return cv2.LUT(frame, lut)


def same_placement(frame, other):
    import cv2
    import numpy as np
    def grid(image):
        return cv2.resize(cv2.cvtColor(image, cv2.COLOR_BGR2GRAY), (80, 80),
                          interpolation=cv2.INTER_AREA).astype("float32")[8:-8, 15:-15]
    a, b = grid(frame), grid(other)
    if min(a.std(), b.std()) < 10:
        return False
    return np.mean(((a-a.mean())/a.std() - (b-b.mean())/b.std()) ** 2) < .035


class Evidence:
    def __init__(self, catalog, zones):
        self.catalog = catalog
        self.signals, self.codes, self.scores = catalog.collect(zones)
        self.frames = 1
        self.model = None
        self.print_conflict = False
        self.primary = self.exact_ids()

    def add_frame(self, zones):
        signals, codes, scores = self.catalog.collect(zones)
        # A previous frame can corroborate an identity but never supply a
        # printing on its own. Include disagreements even on nearly identical art.
        self.print_conflict = self.print_conflict or bool(codes - self.codes)
        for key, ids in signals.items():
            if ids:
                self.signals[key].update(ids)
        for cid in self.scores:
            self.scores[cid] += min(scores[cid], 25)
        self.frames += 1

    def exact_ids(self):
        return set().union(*self.signals.values())

    def corroborated(self):
        return bool(self.primary) and len(self.exact_ids()) == 1 and sum(bool(s) for s in self.signals.values()) >= 2

    def ranked(self):
        return [cid for cid, score in self.scores.most_common(3) if score >= 25]

    def ask_model(self, frame):
        names = {self.catalog.cards[k]: k for k in self.ranked()}
        reply = qwen_read(frame, list(names))
        self.model = "unavailable"
        if not reply:
            return
        title, code, pick = reply
        ids = self.catalog.names.get(normalize_card_name(title), set())
        known = {v[0] for v in self.catalog.prints.get(code, ())} if CODE.fullmatch(code) else set()
        votes = [s for s in (ids, known, {names[pick]} if pick in names else set()) if s]
        if CODE.fullmatch(code) and self.codes and code not in self.codes:
            self.print_conflict = True
        self.model = "inconclusive"
        if len(set().union(*votes)) > 1:
            self.model = "conflict"
        elif votes:
            cid = next(iter(votes[0]))
            if cid in self.ranked() or (ids and len(normalize_card_name(title)) >= 5):
                self.model = "suggestion"
                self.scores[cid] += 75
                self.signals["model"] = {cid}
        # Never turn a model output into a printing or an auto-accept signal.

    def fuse(self, report):
        match = report.get("match_result") or {}
        old = (match.get("candidates") or [{}])[0]
        verified = old.get("card_id") if match.get("identity_confident") else None
        title = match.get("title_review") or {}
        ranked = self.ranked()
        primary_id = next(iter(self.primary)) if len(self.primary) == 1 else None
        cid = (verified or title.get("card_id") or primary_id
               or (ranked[0] if ranked else old.get("card_id")))
        if cid not in self.catalog.cards:
            require_review(report)
            return
        code = next(iter(self.codes)) if len(self.codes) == 1 else None
        variants = self.catalog.prints.get(code, ())
        lang = code.split("-")[1][:2] if code else None
        conflict = bool(self.exact_ids() - {cid} or self.print_conflict or len(self.codes) > 1
                        or self.model == "conflict" or (ranked and ranked[0] != cid))
        read = report.get("best_ocr")
        raw = (getattr(read, "set_id", None) or "").strip().upper()
        digits = (getattr(read, "card_passcode", None) or "").strip()
        conflicts = [old.get("set_code"), raw, report.get("strip_code")]
        if (old.get("card_id") not in (None, cid)
                or (code and any(value and value != code for value in conflicts))
                or (digits.isdecimal() and int(digits) != cid)
                or getattr(read, "conflicting_reads", False)):
            conflict = True
        if variants and not any(v[0] == cid for v in variants):
            conflict = True
        supported = code and variants and not conflict and lang in LANGS
        reason = report.get("capture_review") or ("hybrid_conflict" if conflict else "hybrid_review")
        details = dict(signals=sorted(k for k, v in self.signals.items() if v),
                       conflict=conflict, frames=self.frames, model=self.model,
                       codes=sorted(self.codes)[:3],
                       choices=[self.catalog.cards[k] for k in ranked])
        # Preserve a classic auto result only with an independent print check.
        edition = report.get("edition_analysis") or {}
        if (match.get("auto_accept") and verified and supported and self.corroborated()
                and len(variants) == 1 and not self.model and not report.get("capture_review")
                and not report.get("incomplete_index") and not match.get("ambiguity")
                and old.get("set_code") == raw == code and match.get("language") == lang
                and match.get("rarity_auto_accept") and match.get("language_confidence", 0) >= .9
                and edition.get("confidence", 0) >= .9 and edition.get("accepted")
                and edition.get("edition") in ("1st Edition", "Unlimited")
                and edition["edition"] == match.get("edition")
                and edition.get("first_edition") is (edition["edition"] == "1st Edition")
                and old.get("rarity") not in (None, "", "Unknown")
                and (cid, old.get("rarity"), old.get("image_id"), old.get("variant_id")) in variants
                and old.get("variant_id") and old.get("image_id")):
            match["hybrid_verified"] = True
            return
        report.update(no_card_detected=False, review_reason=reason, match_result={
            "hybrid": details, "auto_accept": False, "ambiguity": True,
            "review_reason": reason, "candidates": [],
            "suggestion": {"name": self.catalog.cards[cid], "card_id": cid,
                           "set_code": code if supported else None},
        })


def require_review(report):
    """Keep the original OCR/art identity but never inherit unverified print metadata."""
    report["hybrid_pending"] = True
    match = report.get("match_result")
    if match is None:
        return
    old = match.get("title_review") or (match.get("candidates") or [{}])[0]
    reason = report.get("capture_review") or "hybrid_review"
    report["match_result"] = {
        "hybrid": dict(signals=["conventional OCR"], frames=1, codes=[], choices=[], conflict=False),
        "suggestion": {"card_id": old.get("card_id"), "name": old.get("name") or "Unknown Card"},
        "candidates": [], "auto_accept": False, "ambiguity": True, "review_reason": reason,
    }
