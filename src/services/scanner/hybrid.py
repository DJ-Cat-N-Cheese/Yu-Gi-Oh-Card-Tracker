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
from src.services.scanner.finish_evidence import concrete_rarity, finish_review, finish_for_manual_codes
from src.services.scanner.local_readers import vision, qwen_read
from src.services.scanner import localized
from src.services.scanner import ocr_confusion
from src.services.scanner.print_rank import PrintRank, identity_points

CODE = re.compile(r"\b[A-Z0-9]{2,6}-(?:[A-Z]{1,3}[0-9]{2,4}|[0-9]{3})\b")
LANGS = {"DE", "EN", "FR", "IT", "ES", "PT", "JP", "KR"}


STATS = re.compile(r"\bATK\s*/?\s*(\d{1,4})\s+DEF\s*/?\s*(\d{1,4})\b")
EXACT = ("title", "code", "passcode")


def _grams(text):
    # Short runs survive isolated OCR errors, wrapping and punctuation changes.
    return {text[i:i + 7] for i in range(len(text) - 6)}


def _words(text):
    return set(re.findall(r"[A-Z]{5,}", text.upper()))


class Catalog:
    def __init__(self, cache):
        self.sources = tuple((lang, id(cards), len(cards)) for lang, cards in cache.items())
        self.title_files = ()
        self.aliases = {}
        self.locales = set()
        self.names = defaultdict(set)
        self.prints = defaultdict(set)
        self.families = set()
        self.codes_by_card = defaultdict(set)
        self.cards = {}
        self.words = defaultdict(set)
        self.stats = defaultdict(set)
        self.descriptions = defaultdict(list)
        for lang, group in list(cache.items()):
            for card in group:
                self.cards.setdefault(card.id, card.name)
                self.names[normalize_card_name(card.name)].add(card.id)
                self.register_title(card.id, card.name, lang)
                for variant in card.card_sets or ():
                    code = variant.set_code.strip().upper()
                    if not code:
                        continue
                    self.codes_by_card[card.id].add(code)
                    self.families.add(code.partition("-")[0])
                    self.prints[code].add(
                        (card.id, variant.set_rarity, variant.image_id, variant.variant_id))
                atk, defense = getattr(card, "atk", None), getattr(card, "def_", None)
                if atk is not None and defense is not None:
                    self.stats[atk, defense].add(card.id)
                    self.descriptions[card.id].append(normalize_card_name(card.desc))
                for word in _words(card.desc or ""):
                    self.words[word].add(card.id)

        # Small local shortlist for installations without RapidFuzz.
        self.trigrams = defaultdict(list)
        if not process:
            for title in self.names:
                for key in set(zip(title, title[1:], title[2:])):
                    self.trigrams[key].append(title)

    def register_title(self, cid, name, lang):
        key = normalize_card_name(name)
        if not key:
            return
        lang = lang.upper()
        self.locales.add(lang)
        owner, locale = self.aliases.get(key, (cid, lang))
        self.aliases[key] = (cid if owner == cid else None, lang if locale == lang else None)

    def title_ids(self, key):
        owner = self.aliases.get(key)
        if owner is None:
            return self.names.get(key, ())
        return (owner[0],) if owner[0] is not None else ()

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

    def _effect_match(self, lines):
        """Compare effect text only within a matching printed ATK/DEF cohort.

        Stats are not an identity. Demand a long, distinctive match and a
        clear lead over other monsters with the same stats.
        """
        pairs = set(STATS.findall(" ".join(lines).upper()))
        if len(pairs) != 1:
            return set()
        pair = tuple(map(int, pairs.pop()))
        candidates = self.stats.get(pair, ())
        body = _grams(normalize_card_name(" ".join(lines[1:])[:2000]))
        if len(body) < 30 or not candidates:
            return set()
        matches = {cid: max((body & _grams(desc) for desc in self.descriptions[cid]), key=len)
                   for cid in candidates}
        counts = Counter(gram for grams in matches.values() for gram in grams)
        first, *rest = sorted(matches, key=lambda cid: len(matches[cid]), reverse=True)
        winner = matches[first]
        lead = len(winner) - (len(matches[rest[0]]) if rest else 0)
        if len(winner) < 28 or lead < 14:
            return set()
        # Shared boilerplate alone is insufficient even for a unique stat line.
        fragment = normalize_card_name(lines[0])
        title = normalize_card_name(self.cards[first])
        overlap = SequenceMatcher(None, fragment, title).find_longest_match().size
        distinctive = sum(1 / counts[g] for g in winner)
        return {first} if overlap >= 5 and distinctive >= 10 else set()

    def _heading_title(self, lines):
        """Primary heading text; skip short top-border/icon noise when line 2 is a real title."""
        if not lines:
            return ""
        first = normalize_card_name(lines[0])
        if len(lines) > 1 and (len(first) < 5 or (len(first) <= 8 and not self.title_ids(first))):
            second = normalize_card_name(lines[1])
            if len(second) >= 5 and (self.title_ids(second) or len(first) < 5):
                return second
        return first

    def collect(self, zones):
        lines, strip = zones
        text = " ".join(lines + strip)
        title = self._heading_title(lines)
        codes, digits, corrections = self.resolve_reads(text)
        evidence = {"title": set(self.title_ids(title)) if len(title) >= 5 else set(),
                    "passcode": digits,
                    "code": {v[0] for code in codes for v in self.prints.get(code, ())}}
        scores = Counter()
        for source, ids in evidence.items():
            for cid in sorted(ids):
                scores[cid] += {"title": 100, "passcode": 105, "code": 125}[source]
        evidence["stats + effect"] = self._effect_match(lines)
        for cid in evidence["stats + effect"]:
            scores[cid] += 100
        evidence["similar title"] = set()
        if 8 <= len(title) <= 62 and not evidence["title"] and title not in self.aliases:
            # Collapse aliases by ID before measuring the margin. A short
            # fragment of a common name must not select an arbitrary card.
            titles = Counter()
            for key, score in self.approximate(title):
                if len(title) >= 14 and len(title) >= .65 * len(key) and (key.endswith(title) or key.startswith(title)):
                    score = max(score, 91)
                for cid in self.title_ids(key):
                    titles[cid] = max(titles[cid], score)
            for cid, score in titles.items():
                scores[cid] += score * .8
            if titles:
                (best, score), *others = titles.most_common(2)
                if score >= 89 and (not others or score - others[0][1] >= 5):
                    evidence["similar title"].add(best)
        for word in sorted(_words(text)):
            ids = self.words.get(word, ())
            if 0 < len(ids) <= 35:
                for cid in sorted(ids):
                    scores[cid] += min(15, 35 / len(ids))
        return evidence, codes, scores, corrections

    def resolve_reads(self, text):
        """Print codes and passcodes in ``text`` after OCR confusion correction (#666).

        A read that is not in the catalog but has exactly one real look-alike is
        corrected. A read with a real look-alike besides itself (or several) adds
        every real option, so the codes disagree and the scan goes to review.
        """
        upper = text.upper()
        codes = set(CODE.findall(upper))
        digits = {int(p) for p in re.findall(r"\b[0-9]{8}\b", text) if int(p) in self.cards}
        corrections = []
        for fix in ocr_confusion.correct_text(upper, self.prints.__contains__, self.cards.__contains__):
            if fix.status == "unknown":
                continue
            if fix.status == "exact":
                if fix.kind == "code":
                    codes.add(fix.value)
                continue
            if fix.kind == "code" and _numeric_zero_alias(fix):
                continue  # #665 owns O/0 in the number's leading digit (exact read + competitor checks)
            corrections.append(fix)
            bucket = codes if fix.kind == "code" else digits
            if fix.kind == "code":
                codes.discard(fix.read)
            else:
                digits.discard(int(fix.read) if fix.read.isdigit() else None)
            if fix.status == "corrected":
                bucket.add(fix.value if fix.kind == "code" else int(fix.value))
            else:  # ambiguous: every real option stays, so the reads conflict
                bucket.update(fix.options if fix.kind == "code" else (int(o) for o in fix.options))
        return codes, digits, corrections


_EN_LEADING_ZERO = re.compile(r"[A-Z0-9]{2,6}-EN0[0-9]{2}")


def _numeric_zero_alias(fix):
    """An EN read whose 3-digit number starts with O read for 0 (``BOX1-ENO23``):
    _review_numeric_code and catalog_print own that case, with their exact-read and
    competitor checks (#665)."""
    read = fix.read
    return (len(read) >= 3 and read[-3] == "O"
            and any(_EN_LEADING_ZERO.fullmatch(o) and len(o) == len(read)
                    for o in fix.options if o != read))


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
    # A shared desk and border can dominate the full frame. Also require
    # local texture agreement in the central artwork across a focus change.
    if np.mean(((a-a.mean())/a.std() - (b-b.mean())/b.std()) ** 2) >= .035:
        return False
    def detail(grid):
        center = grid[10:54, 4:-4]
        return center - cv2.GaussianBlur(center, (0, 0), 2)
    x, y = detail(a), detail(b)
    return min(x.std(), y.std()) >= 1 and np.mean(x*y) >= .85 * x.std() * y.std()


class Evidence:
    def __init__(self, catalog, zones):
        self.catalog = catalog
        self.signals, self.codes, self.scores, self.corrections = catalog.collect(zones)
        self.print_rank = PrintRank(catalog, self.signals, self.codes)
        self.frames = 1
        self.model = None
        self.model_attempted = False
        self.print_conflict = False
        self.primary = self.exact_ids()
        self.native_title = set(self.signals["title"])
        self.headings = set(self.native_title)
        self.pair_verified = False
        self.primary_passcodes = set(self.signals["passcode"])
        self.primary_sources = sum(bool(self.signals[k]) for k in EXACT)
        self.allow_auto = True
        self.print_supported = True
        self._prior_codes = set()
        self._strip_scores = {}
        self._repeat_code = None
        self.weak_prior_code = None
        self.recheck_print = None
        self.title_languages = set()
        self.observe_language(zones)

    def observe_language(self, zones):
        if zones[0]:
            key = self.catalog._heading_title(zones[0])
            cid, lang = self.catalog.aliases.get(key, (None, None))
            if cid and lang and len(key) >= 5:
                self.title_languages.add(lang)

    def needs_local_review(self):
        return bool(self.title_languages - {"EN"} or any(
            localized.PRINT.fullmatch(code) and not code.split("-")[1].startswith("EN")
            for code in self.codes | self._prior_codes))

    def add_frame(self, zones, *, same_photo=False):
        signals, codes, scores, corrections = self.catalog.collect(zones)
        self.corrections.extend(c for c in corrections if c not in self.corrections)
        self.observe_language(zones)
        repeated_prior = self.frames > 1
        if same_photo:
            # Enhancement of the primary is not another observation. Only
            # suggest a recovered code when a separate identity cue agrees.
            self.allow_auto = False
            self.headings.update(signals["title"])
            if codes and not self.codes:
                anchors = set().union(*(s[k] for s in (self.signals, signals)
                                        for k in ("title", "passcode", "stats + effect", "similar title")))
                self.print_supported = len(anchors) == 1 and anchors == signals["code"]
            self.codes.update(codes)
        else:
            # Never source a print from a prior photo, even on identical art.
            self._prior_codes.update(codes)
            self.frames = 2
        if self.codes and self._prior_codes - self.codes:
            self.print_conflict = True
        for key, ids in signals.items():
            self.signals[key].update(ids)
        for cid, score in scores.items():
            bonus = 0 if same_photo or repeated_prior else min(self.scores[cid], score, 25)
            self.scores[cid] = max(self.scores[cid], score) + bonus

    def add_camera_pair(self, current, previous):
        """Two distinct, aligned exposures. Never infer a missing digit or a language."""
        eligible = self.allow_auto
        existing_codes = bool(self.codes)
        zones, codes = current
        self._strip_scores = {key: value for key, value in codes.items() if key not in self.codes}
        self.add_frame(zones, same_photo=True)
        if not existing_codes and (not codes or max(codes.values()) < .45):
            self.print_supported = False
        if previous is None:
            return
        prior, other = previous
        prior_native = set(self._prior_codes)
        self.add_frame(prior)
        # Keep low-confidence out-of-catalog prior fragments as an auto
        # veto. An unlisted family cannot overrule a corroborated
        # foreground printing for a review-only suggestion.
        if len(other) == 1:
            token = next(iter(other))
            if (other[token] < .45 and token not in self.catalog.prints
                    and token.partition("-")[0] not in self.catalog.families
                    and token not in prior_native and token not in self.codes
                    and re.fullmatch(r"[A-Z0-9]{2,6}-EN0[0-9]{2}", token)):
                self.weak_prior_code = token
        # Two strong reads can recover a missing review field. They do
        # not replace the identity and edition checks needed for a write.
        if len(codes) == 1 and codes.keys() == other.keys():
            token = next(iter(codes))
            if min(codes[token], other[token]) >= .9:
                self._repeat_code = token
            elif min(codes[token], other[token]) >= .6 and max(codes[token], other[token]) >= .8:
                self.recheck_print = token
        # A retry cannot independently verify its own pixels. Require the
        # exact title and code on both originals and accurate native heading.
        self.pair_verified = bool(
            eligible and len(codes) == 1 and codes.keys() == other.keys()
            and min(*codes.values(), *other.values()) >= .9
            and zones[0] == prior[0] and len(self.native_title) == 1
            and set(self.catalog.title_ids(zones[0][0])) == self.native_title
            and self.native_title == self.supported_ids() == self.signals["code"]
            and not self.print_conflict and len(self.codes) == 1
        )
        self.allow_auto = self.pair_verified

    def _corrected(self, value):
        """``value`` after confusion correction when it has exactly one real look-alike."""
        fix = ocr_confusion.correct_code(value, self.catalog.prints.__contains__)
        if fix.status == "corrected" and not _numeric_zero_alias(fix):
            return fix.value
        return value

    def exact_ids(self):
        return set().union(*(self.signals[k] for k in EXACT))

    def supported_ids(self):
        return set().union(*self.signals.values())

    def corroborated(self):
        return (self.primary_sources >= 2 or self.pair_verified) and len(self.supported_ids()) == 1 and not self.print_conflict

    def ranked(self):
        ranked = [cid for cid, score in self.scores.most_common(3) if score >= 25]
        owner = self.print_rank.owner
        if owner and self.print_rank.serial:
            leaders = [cid for cid, _ in identity_points(self.signals)]
            if leaders and leaders[0] == owner:
                return list(dict.fromkeys(leaders + ranked))[:3]
        return ranked

    def ask_model(self, frame):
        if self.model_attempted:
            return
        self.model_attempted = True
        names = {self.catalog.cards[k]: k for k in self.ranked()}
        reply = qwen_read(frame, list(names))
        self.model = "unavailable"
        if not reply:
            return
        title, code, pick = reply
        ids = set(self.catalog.title_ids(normalize_card_name(title)))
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

    def _review_numeric_code(self, cid):
        """Keep an exact primary read alongside a competing numeric-zero glyph.

        No prefix, language or digit is inferred. A real competing catalog
        printing always vetoes the suggestion, even for the same identity.
        """
        observed = self.codes | self._prior_codes
        if (self.weak_prior_code and self.signals["title"] == {cid}
                and any(c.endswith(self.weak_prior_code[-6:]) and c in self.catalog.prints for c in self.codes)):
            observed.discard(self.weak_prior_code)
        if (len(observed) != 2 or self.model or self.needs_local_review()
                or self.supported_ids() != {cid}):
            return None
        exact = {value for value in observed if value in self.catalog.prints}
        if len(exact) != 1:
            return None
        code = next(iter(exact))
        other = next(iter(observed - exact))
        if (code not in self.codes or not re.fullmatch(r"[A-Z0-9]{2,6}-EN0[0-9]{2}", code)
                or other != code[:-3] + "O" + code[-2:]
                or {row[0] for row in self.catalog.prints[code]} != {cid}):
            return None
        # A weak code-only crop cannot supply identity without a second cue.
        anchored = any(ids for key, ids in self.signals.items() if key != "code")
        if self._strip_scores.get(code, 1.) < (.45 if anchored else .75):
            return None
        return code

    def fuse(self, report, *, frame=None, images_dir="data/images"):
        match = report.get("match_result") or {}
        old = (match.get("candidates") or [{}])[0]
        verified = old.get("card_id") if match.get("identity_confident") else None
        title = match.get("title_review") or {}
        ranked = self.ranked()
        primary_id = next(iter(self.primary)) if len(self.primary) == 1 else None
        supported_ids = self.supported_ids()
        unique = next(iter(supported_ids)) if len(supported_ids) == 1 else None
        # A stack can expose the previous card's footer. Never let a lone
        # passcode win over the current heading. Disagreement always vetoes
        # printing and automation, even with a clear title for review.
        heading = next(iter(self.headings)) if len(self.headings) == 1 else None
        if self.primary_passcodes and self.signals["similar title"] - self.primary_passcodes and not heading:
            require_review(report, abstain=True)
            return
        cid = heading or verified or title.get("card_id") or primary_id or unique
        # A cropped title may closely resemble a shorter, different name.
        # Keep both votes so the disagreement still vetoes any print.
        aligned = self.signals.get("Print fragment and local artwork")
        if (not cid and aligned and len(aligned) == 1 and len(self.signals["similar title"]) == 1
                and {k for k, ids in self.signals.items() if ids} == {"similar title", "Print fragment and local artwork"}):
            candidate = next(iter(aligned))
            fuzzy = next(iter(self.signals["similar title"]))
            names = [normalize_card_name(self.catalog.cards[k]) for k in (candidate, fuzzy)]
            if SequenceMatcher(None, *names).find_longest_match().size >= 6:
                cid = candidate
        if cid not in self.catalog.cards:
            # A weak conventional winner or unresolved tie is not a suggestion.
            require_review(report, abstain=True)
            return
        print_rank = self.print_rank.resolve(self, cid)
        code = next(iter(self.codes)) if len(self.codes) == 1 else None
        numeric = self._review_numeric_code(cid)
        code = numeric or code
        variants = self.catalog.prints.get(code, ())
        lang = code.split("-")[1][:2] if code else None
        other_conflict = bool(title.get("card_id") not in (None, cid)
                        or match.get("conflicting_evidence")
                        or self.model == "conflict" or (ranked and ranked[0] != cid))
        read = report.get("best_ocr")
        raw = (getattr(read, "set_id", None) or "").strip().upper()
        digits = (getattr(read, "card_passcode", None) or "").strip()
        conflicts = [old.get("set_code"), raw, report.get("strip_code")]
        # A read that corrects to the chosen code (one real look-alike) agrees with it (#666).
        # Auto-accept below still compares the literal read, so a correction never adds confidence.
        fixed = {value: self._corrected(value) for value in conflicts if value}
        if (old.get("card_id") not in (None, cid)
                or (code and any(value and fixed[value] != code for value in conflicts))
                or (digits.isdecimal() and int(digits) != cid)
                or getattr(read, "conflicting_reads", False)):
            other_conflict = True
        if variants and not any(v[0] == cid for v in variants):
            other_conflict = True
        if not numeric and (self.print_conflict or len(self.codes) > 1):
            other_conflict = True
        conflict = bool(other_conflict or supported_ids - {cid})
        self.passcode_only_conflict = (conflict and not other_conflict
                                       and all(not ids - {cid} for key, ids in self.signals.items()
                                               if key != "passcode"))
        language = report.get("language_analysis") or {}
        repeated = (not self.print_supported and code and code == self._repeat_code
                    and re.fullmatch(r"[A-Z0-9]{2,6}-EN[0-9]{3}", code)
                    and {row[0] for row in variants} == {cid} and not self.needs_local_review())
        if (numeric or repeated) and language.get("confidence", 0) >= .9 and language.get("language") != "EN":
            conflict = True
        supported = (self.print_supported or numeric or repeated) and code and variants and not conflict and lang in LANGS
        reason = report.get("capture_review") or ("hybrid_conflict" if conflict else "hybrid_review")
        details = dict(signals=sorted(k for k, v in self.signals.items() if v),
                       conflict=conflict, frames=self.frames, model=self.model,
                       codes=sorted(self.codes)[:3],
                       choices=[self.catalog.cards[k] for k in ranked])
        if print_rank.get("ranked_print_auto") and (
                old.get("card_id") not in (None, cid) or title.get("card_id") not in (None, cid)
                or verified not in (None, cid) or match.get("conflicting_evidence")
                or (digits.isdecimal() and int(digits) != cid)
                or getattr(read, "conflicting_reads", False)
                or any(c and c not in self.codes for c in conflicts)):
            print_rank["ranked_print_auto"] = False
        details.update(print_rank)
        if self.corrections:
            details["ocr_corrections"] = [c.as_dict() for c in self.corrections]
            for c in self.corrections:
                if c.status == "corrected":
                    details["signals"].append(f"OCR read {c.read} corrected to {c.value} (only real look-alike)")
                else:
                    details["signals"].append(f"OCR read {c.read} is ambiguous: {', '.join(c.options)} all exist · choose")
        if numeric and supported:
            details["numeric_code_review"] = True
            details["codes"] = sorted(self.codes | self._prior_codes)
            details["signals"].append("Exact catalog code read alongside O/0 ambiguity · confirm printing")
        if repeated and supported:
            details["signals"].append("Same code on both frames · confirm printing")
        if self.pair_verified and supported and not numeric and not repeated:
            details["signals"].append("Title and code confirmed on both frames")
            details["confirmed_code"] = code
        # Never turn the only rarity in the catalog into a visual observation.
        visual = report.get("rarity_analysis") or {}
        edition = report.get("edition_analysis") or {}
        # Absence of ink cannot distinguish Unlimited from a clipped footer.
        phrase = {"EN": r"1ST\s*EDITION", "DE": r"1\.\s*AUFLAGE"}.get(lang)
        edition_text = (getattr(read, "roi_1st_ed_text", None) or "").strip().upper()
        paired_finish = (phrase and re.fullmatch(phrase, edition_text)
                         and visual.get("visual_tier") == old.get("rarity")
                         and visual.get("rarity_auto_accept") and not visual.get("ambiguity")
                         and visual.get("temporal_support") and visual.get("rarity_confidence", 0) >= .95
                         and edition.get("edition") == "1st Edition" and edition.get("ink_ratio", 0) > 0
                         and report.get("orientation_angle") == 0 and report.get("frame_count") == 2)
        if (not numeric and not repeated and self.allow_auto and not self.needs_local_review()
                and not self.corrections  # a corrected or ambiguous read never auto-accepts (#666)
                and (not self.pair_verified or paired_finish) and match.get("auto_accept")
                and verified and supported and self.corroborated()
                and len(variants) == 1 and not self.model and not report.get("capture_review")
                and not report.get("incomplete_index") and not match.get("ambiguity")
                and old.get("set_code") == raw == code and match.get("language") == lang
                and match.get("rarity_auto_accept") and match.get("language_confidence", 0) >= .9
                and edition.get("confidence", 0) >= .9 and edition.get("accepted")
                and edition.get("edition") in ("1st Edition", "Unlimited")
                and edition["edition"] == match.get("edition")
                and edition.get("first_edition") is (edition["edition"] == "1st Edition")
                and concrete_rarity(old.get("rarity"))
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
        if self.needs_local_review():
            localized.prepare(report, self)
        elif supported:
            finish_review(report["match_result"], variants, frame, images_dir)
        elif (not conflict and not self.codes and not raw and not report.get("strip_code")
              and not self._prior_codes and (verified == cid or cid in supported_ids)):
            finish = finish_for_manual_codes(self.catalog, cid, frame, images_dir)
            if finish:
                details["finish"] = finish


def require_review(report, abstain=False):
    """Keep the original OCR/art identity but never inherit unverified print metadata."""
    report["hybrid_pending"] = True
    report["hybrid_abstain"] = bool(abstain or report.get("hybrid_abstain"))
    match = report.get("match_result")
    if match is None:
        return
    old = match.get("title_review") or (match.get("candidates") or [{}])[0]
    if abstain or not (match.get("title_review") or match.get("identity_confident")):
        old = {}
    reason = report.get("capture_review") or "hybrid_review"
    report["match_result"] = {
        "hybrid": dict(signals=["conventional OCR"], frames=1, codes=[], choices=[], conflict=False),
        "suggestion": {"card_id": old.get("card_id"), "name": old.get("name") or "Unknown Card"},
        "candidates": [], "auto_accept": False, "ambiguity": True, "review_reason": reason,
    }


def _model_view(frame):
    """Keep title pixels and magnify up to three candidate print lines in one request."""
    import cv2
    import numpy as np
    from src.services.scanner.line_review import _strips

    h, w = frame.shape[:2]
    if w >= h or h < 960:
        return frame
    parts = [cv2.resize(frame[:int(h * .32)], (560, 320), interpolation=cv2.INTER_AREA)]
    for strip in _strips(frame):
        band = strip[22:99]
        strong = cv2.addWeighted(band, 2, cv2.GaussianBlur(band, (0, 0), 2), -1, 0)
        parts.append(cv2.resize(strong, (560, 154), interpolation=cv2.INTER_CUBIC))
    return np.vstack(parts) if len(parts) > 1 else frame


def model_review(report, evidence, frame, prior, scanner, images_dir):
    """Opt-in, manual only. No shortlist to echo, no model-only printing."""
    match = report.get("match_result") or {}
    detail = match.get("hybrid") or {}
    suggestion = match.get("suggestion") or {}
    current = suggestion.get("card_id")
    if (evidence.model_attempted or evidence.model or report.get("incomplete_index")
            or match.get("auto_accept")
            or match.get("hybrid_verified") or match.get("identity_confident")
            or match.get("candidates") or suggestion.get("set_code")
            or detail.get("finish") or detail.get("localized")):
        return
    catalog = evidence.catalog
    token = next(iter(evidence.codes)) if len(evidence.codes) == 1 else None
    language = report.get("language_analysis") or {}
    # Only revisit a known identity when a single observed code is missing
    # a second reader. A competing printing can never be settled by the model.
    check_code = (current and token and not detail.get("conflict") and not detail.get("print_unresolved")
                  and not evidence.print_conflict and not evidence.needs_local_review()
                  and re.fullmatch(r"[A-Z0-9]{2,6}-EN[0-9]{3}", token)
                  and evidence._strip_scores.get(token, 1.) >= .45
                  and evidence.supported_ids() == {current}
                  and {row[0] for row in catalog.prints.get(token, ())} == {current}
                  and not evidence._prior_codes - {token} and not set(detail.get("codes", [])) - {token}
                  and not set(detail.get("projected_words", [])) - {token}
                  and not any(v and v != token for v in (report.get("strip_code"),
                                                         getattr(report.get("best_ocr"), "set_id", None)))
                  and (language.get("confidence", 0) < .9 or language.get("language") == "EN"))
    if current and not detail.get("conflict") and not check_code:
        return
    evidence.model_attempted = True
    reply = qwen_read(_model_view(frame), [])
    if not reply:
        return
    title, code, _ = reply
    key = normalize_card_name(title)
    ids = set(catalog.title_ids(key))
    if len(key) < 5 or len(ids) != 1:
        return
    cid = next(iter(ids))
    if cid not in catalog.cards or any(owner != cid for owner, *_ in catalog.prints.get(code, ())):
        return
    if check_code:
        if cid != current or token != code:
            return
    elif current == cid:
        return
    from src.services.scanner.camera_read import aligned_headings

    candidates = ids | evidence.supported_ids()
    if current:
        candidates.add(current)
    if aligned_headings(frame, catalog, images_dir, candidates) != ids:
        return
    if current and cid != current and (
            prior is None or aligned_headings(prior, catalog, images_dir, candidates) != ids):
        return

    evidence.model = "suggestion"
    evidence.allow_auto = False
    reason = report.get("capture_review") or match.get("review_reason") or "hybrid_review"
    details = dict(detail, frames=evidence.frames, model=evidence.model,
                   conflict=bool(detail.get("conflict") or candidates - ids),
                   signals=[*detail.get("signals", ()), "Local model title and foreground artwork"])
    details.setdefault("codes", sorted(evidence.codes)[:3])
    details["choices"] = list(dict.fromkeys([catalog.cards[cid], *detail.get("choices", ())]))[:3]
    report.update(no_card_detected=False, review_reason=reason, match_result=dict(
        hybrid=details, suggestion=dict(card_id=cid, name=catalog.cards[cid], set_code=token if check_code else None),
        auto_accept=False, candidates=[], ambiguity=True, review_reason=reason))
    if check_code:
        details["signals"].append("Primary print code corroborated by local model")
        finish_review(report["match_result"], catalog.prints[token], frame, images_dir)
