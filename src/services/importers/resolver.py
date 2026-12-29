from __future__ import annotations

import re
from typing import Any, Callable, Dict, List, Mapping, Optional, Set, Tuple, Union

from src.core import rarities
from src.core.models import ApiCard, ApiCardSet
from src.core.utils import (
    LANGUAGE_TO_LEGACY_REGION_MAP,
    REGION_TO_LANGUAGE_MAP,
    generate_variant_id,
    normalize_card_name,
    normalize_set_code_format_safe,
    printing_variant_id,
)
from src.services.importers.models import (
    AmbiguousImportItem,
    FailedImportRow,
    ImportRecord,
    ResolvedImportItem,
    VariantCandidate,
    matching_rarities,
    normalize_condition,
    normalize_language,
    normalize_rarity,
)


_LETTERS = re.compile(r"[A-Z0-9]+-([A-Z]+)\d+$")


def _variant_image_id(card: ApiCard, card_set: ApiCardSet) -> Optional[int]:
    if card_set.image_id is not None:
        return card_set.image_id
    if card.card_images:
        return card.card_images[0].id
    return card.id


def _variant_id_for(
    card: ApiCard,
    card_set: ApiCardSet,
    image_id: Optional[int] = None,
    set_code: Optional[str] = None,
    rarity: Optional[str] = None,
) -> str:
    resolved_img = image_id if image_id is not None else _variant_image_id(card, card_set)
    effective_set_code = set_code if set_code is not None else card_set.set_code
    effective_rarity = rarity if rarity is not None else card_set.set_rarity
    if (
        card_set.variant_id
        and resolved_img == _variant_image_id(card, card_set)
        and effective_set_code == card_set.set_code
        and effective_rarity == card_set.set_rarity
    ):
        return card_set.variant_id
    return generate_variant_id(card.id, effective_set_code, effective_rarity, resolved_img, card_set.set_name)


def _names_compatible(name_a: str, name_b: str) -> bool:
    """Check whether two card names are plausibly the same card (prevents set-code collisions)."""
    norm_a = normalize_card_name(name_a)
    norm_b = normalize_card_name(name_b)
    if not norm_a or not norm_b:
        return True
    if norm_a == norm_b or norm_a in norm_b or norm_b in norm_a:
        return True
    w1 = set(re.findall(r"[a-z0-9]+", name_a.lower()))
    w2 = set(re.findall(r"[a-z0-9]+", name_b.lower()))
    return bool(w1.intersection(w2))


def _name_similarity(str1: str, str2: str) -> float:
    if not str1 or not str2:
        return 0.0
    s1, s2 = str1.lower().strip(), str2.lower().strip()
    if s1 == s2:
        return 1.0
    if s1 in s2 or s2 in s1:
        return 0.8
    w1, w2 = set(s1.split()), set(s2.split())
    if w1 and w2:
        return len(w1.intersection(w2)) / len(w1.union(w2))
    return 0.0


def _dedupe_variant_pairs(
    pairs: List[Tuple[ApiCard, ApiCardSet]]
) -> List[Tuple[ApiCard, ApiCardSet]]:
    seen = set()
    unique: List[Tuple[ApiCard, ApiCardSet]] = []
    for card, card_set in pairs:
        vid = _variant_id_for(card, card_set)
        key = (card.id, vid)
        if key not in seen:
            seen.add(key)
            unique.append((card, card_set))
    return unique


class VariantResolver:
    """
    Shared O(1) card and variant resolver backed by YugiohService's format-safe lookup indexes.
    Zero NiceGUI imports; accepts any ygo_service implementing the #540 lookup API.
    """

    def __init__(self, ygo_service: Any, default_language: str = "en",
                 doubts: Optional[Callable[[], Mapping[str, Mapping[str, Any]]]] = None):
        """``doubts``: codes whose rarities the catalog possibly does not all know; the owner is asked about them."""
        self.ygo_service = ygo_service
        self.doubts = doubts or dict
        self.default_language = default_language
        # Lazy set-name -> prefix index keyed by (service_id, card_count)
        self._set_name_cache_key: Optional[Tuple[int, int]] = None
        self._set_name_to_prefix: Dict[str, str] = {}
        self._set_name_prefixes: Dict[str, Set[str]] = {}
        self._letters_key: Optional[Tuple[int, int]] = None
        self._letters: Dict[str, Set[int]] = {}

    # ------------------------------------------------------------------
    # Low-level O(1) wrappers (gracefully handle minimal mocks in tests)
    # ------------------------------------------------------------------

    def _lookup_card_by_id(self, card_id: int) -> Optional[ApiCard]:
        fn = getattr(self.ygo_service, "lookup_card_by_id_or_image", None)
        if callable(fn):
            card = fn(card_id, language=self.default_language, fallback_languages=True)
            if card is not None:
                return card
        get_card = getattr(self.ygo_service, "get_card", None)
        if callable(get_card):
            return get_card(card_id)
        return None

    def _lookup_by_passcode(self, passcode: Union[str, int]) -> Optional[ApiCard]:
        fn = getattr(self.ygo_service, "lookup_by_passcode", None)
        if callable(fn):
            return fn(passcode, language=self.default_language, fallback_languages=True)
        raw = str(passcode).strip()
        if raw.isdigit():
            return self._lookup_card_by_id(int(raw))
        return None

    def _lookup_by_exact_set_code(self, set_code: str) -> List[Tuple[ApiCard, ApiCardSet]]:
        fn = getattr(self.ygo_service, "lookup_by_exact_set_code", None)
        if callable(fn):
            return fn(set_code, language=self.default_language, fallback_languages=True)
        return []

    def _lookup_by_format_safe_set_code(self, set_code: str) -> List[Tuple[ApiCard, ApiCardSet]]:
        fn = getattr(self.ygo_service, "lookup_by_format_safe_set_code", None)
        if callable(fn):
            return fn(set_code, language=self.default_language, fallback_languages=True)
        return []

    def _lookup_by_normalized_name(self, name: str) -> Optional[ApiCard]:
        fn = getattr(self.ygo_service, "lookup_by_normalized_name", None)
        if callable(fn):
            card = fn(name, language=self.default_language, fallback_languages=True)
            if card is not None:
                return card
        search = getattr(self.ygo_service, "search_by_name", None)
        if callable(search):
            return search(name, language=self.default_language)
        return None

    def _ensure_set_name_index(self) -> Dict[str, str]:
        cards_cache = getattr(self.ygo_service, "_cards_cache", {})
        cards = cards_cache.get(self.default_language, []) if isinstance(cards_cache, dict) else []
        cache_key = (id(self.ygo_service), len(cards))
        if self._set_name_cache_key == cache_key:
            return self._set_name_to_prefix

        mapping: Dict[str, str] = {}
        every: Dict[str, Set[str]] = {}
        for card in cards:
            for card_set in card.card_sets:
                if card_set.set_name and card_set.set_code and "-" in card_set.set_code:
                    prefix = card_set.set_code.split("-", 1)[0].upper()
                    mapping.setdefault(card_set.set_name.strip().lower(), prefix)
                    every.setdefault(card_set.set_name.strip().lower(), set()).add(prefix)
        renamed = getattr(self.ygo_service, "source_set_names", None)
        names = renamed(self.default_language) if callable(renamed) else None
        if isinstance(names, dict):  # a file has the name of the sources, not a corrected one
            for (prefix, _), name in names.items():
                mapping.setdefault(name.strip().lower(), prefix.upper())
                every.setdefault(name.strip().lower(), set()).add(prefix.upper())

        self._set_name_cache_key = cache_key
        self._set_name_to_prefix, self._set_name_prefixes = mapping, every
        return mapping

    def prefix_of_set_name(self, name: Optional[str]) -> Optional[str]:
        """The set code prefix, if ``name`` is the whole name of exactly one set."""
        self._ensure_set_name_index()
        prefixes = self._set_name_prefixes.get((name or "").strip().lower(), set())
        return next(iter(prefixes)) if len(prefixes) == 1 else None

    def has_set_prefix(self, prefix: str) -> bool:
        """Whether a set of the catalog has this code, e.g. "LOB"."""
        self._ensure_set_name_index()
        return any(prefix.strip().upper() in prefixes for prefixes in self._set_name_prefixes.values())

    def infer_set_prefix(self, set_name: Optional[str] = None, url: Optional[str] = None) -> Optional[str]:
        """Resolve a set name or Cardmarket URL slug to its set code prefix using the cached index."""
        index = self._ensure_set_name_index()
        if not index:
            return None

        queries: List[str] = []
        if set_name and set_name.strip():
            queries.append(set_name.strip().lower())
        if url and "/" in url:
            parts = url.rstrip("/").split("/")
            if len(parts) >= 2:
                queries.append(parts[-2].replace("-", " ").strip().lower())

        for q in queries:
            if q in index:
                return index[q]
            for name_lower, prefix in index.items():
                if q in name_lower or name_lower in q:
                    return prefix
        return None

    def letters_of_set(self, prefix: str) -> Set[int]:
        """How many letters the codes of a set have before the number: 0 (LOB-001), 1 (LOB-E001), 2 (LOB-EN001)."""
        cards = (getattr(self.ygo_service, "_cards_cache", None) or {}).get(self.default_language) or []
        key = (id(cards), len(cards))
        if self._letters_key != key:
            found: Dict[str, Set[int]] = {}
            for card in cards:
                for printed in card.card_sets or []:
                    code = re.match(r"^([A-Z0-9]+)-([A-Z]{0,2})\d+$", printed.set_code.strip().upper())
                    if code:
                        found.setdefault(code[1], set()).add(len(code[2]))
            self._letters_key, self._letters = key, found
        return self._letters.get(prefix.strip().upper(), set())

    # ------------------------------------------------------------------
    # ImportRecord Resolution
    # ------------------------------------------------------------------

    def _lookup_set_code_candidates(
        self,
        set_code: str,
        name_hint: Optional[str] = None,
    ) -> List[Tuple[ApiCard, ApiCardSet]]:
        """
        Format-safe O(1) lookup by set code.
        Tries exact set code first, then format-safe key (preserving 2-letter vs 1-letter vs 0-letter).
        """
        hits = self._lookup_by_exact_set_code(set_code)
        if not hits:
            hits = self._lookup_by_format_safe_set_code(set_code)
        if not hits:
            return []
        if name_hint:
            compatible = [(c, s) for c, s in hits if _names_compatible(name_hint, c.name)]
            if compatible:
                return _dedupe_variant_pairs(compatible)
            # Name strongly mismatches the set code -> reject false match
            return []
        return _dedupe_variant_pairs(hits)

    def _lookup_prefix_number_candidates(
        self,
        prefix: str,
        number: str,
        language: str,
        name_hint: Optional[str] = None,
        said: bool = False,
    ) -> List[Tuple[ApiCard, ApiCardSet]]:
        """
        Resolve (set_prefix, card_number) when no region prefix was embedded in the input.
        Checks 2-letter, 1-letter legacy, and 0-letter neutral formats cleanly without cross-era collisions.
        Within one format the code of the language counts, the English one only if the catalog does not have it.
        ``said``: the source names the language. Then a code of a third one (BLCR-G052 for an English card) is not meant, if
        another code of that card fits. An English code stays, because it also stands for languages the catalog does not list.
        """
        pref = prefix.strip().upper()
        num = number.strip().upper()
        lang = normalize_language(language)

        legacy = LANGUAGE_TO_LEGACY_REGION_MAP.get(lang) or "E"
        formats = [
            [f"{pref}-{lang}{num}", f"{pref}-EN{num}"],  # 2-letter region (e.g. LOB-DE001, LOB-EN001)
            [f"{pref}-{legacy}{num}", f"{pref}-E{num}"],  # 1-letter legacy region (e.g. LOB-G001, LOB-E001)
            [f"{pref}-{num}"],  # 0-letter neutral (e.g. LOB-001)
        ]

        # Collect matches per format class (exact first, then format-safe)
        all_hits: List[Tuple[ApiCard, ApiCardSet]] = []
        for codes in formats:
            known = [code for code in codes if self._lookup_by_exact_set_code(code)]
            for code in known or codes:
                hits = self._lookup_set_code_candidates(code, name_hint=name_hint)
                if hits:
                    all_hits.extend(hits)
                    break
        # The name of one of them exactly: the others only share a word with it (LOB-003 and LOB-E003 can be two cards).
        exact = [hit for hit in all_hits if name_hint and normalize_card_name(hit[0].name) == normalize_card_name(name_hint)]
        all_hits = exact or all_hits
        if said:
            meant = [hit for hit in all_hits if (code := _LETTERS.match(hit[1].set_code.strip().upper())) is None
                     or REGION_TO_LANGUAGE_MAP.get(code[1], lang) in (lang, "EN")]
            fits = {card.id for card, _ in meant}
            all_hits = [hit for hit in all_hits if hit in meant or hit[0].id not in fits]
        # Letters that name no language, such as SDK-A034, are a printing of their own as well.
        other = re.compile(rf"{re.escape(pref)}-([A-Z]+){re.escape(num)}")
        for card in {c.id: c for c, _ in all_hits}.values():
            all_hits += [(card, s) for s in card.card_sets
                         if (code := other.fullmatch(s.set_code.strip().upper())) and code[1] not in REGION_TO_LANGUAGE_MAP]
        return _dedupe_variant_pairs(all_hits)

    def _filter_by_rarity(
        self,
        candidates: List[Tuple[ApiCard, ApiCardSet]],
        rarity: Optional[str],
    ) -> List[Tuple[ApiCard, ApiCardSet]]:
        if not rarity:
            return candidates
        meant = matching_rarities(rarity, [s.set_rarity for _, s in candidates])
        return [(c, s) for c, s in candidates if s.set_rarity in meant]

    def _filter_by_image_id(
        self,
        candidates: List[Tuple[ApiCard, ApiCardSet]],
        image_id: Optional[int],
    ) -> List[Tuple[ApiCard, ApiCardSet]]:
        if image_id is None:
            return candidates
        matched = [
            (c, s)
            for c, s in candidates
            if _variant_image_id(c, s) == image_id or s.image_id == image_id
        ]
        return matched

    def _filter_by_set_code(
        self,
        candidates: List[Tuple[ApiCard, ApiCardSet]],
        set_code: Optional[str],
    ) -> List[Tuple[ApiCard, ApiCardSet]]:
        if not set_code:
            return candidates
        code_upper = set_code.strip().upper()
        exact = [(c, s) for c, s in candidates if s.set_code.strip().upper() == code_upper]
        if exact:
            return exact

        fmt_key = normalize_set_code_format_safe(code_upper)
        fmt_matches = [
            (c, s)
            for c, s in candidates
            if normalize_set_code_format_safe(s.set_code) == fmt_key
        ]
        return fmt_matches

    def _to_candidate(self, card: ApiCard, card_set: ApiCardSet, score: float = 0.0) -> VariantCandidate:
        img_id = _variant_image_id(card, card_set)
        return VariantCandidate(
            card_id=card.id,
            card_name=card.name,
            variant_id=_variant_id_for(card, card_set, img_id),
            set_code=card_set.set_code,
            set_name=card_set.set_name,
            rarity=card_set.set_rarity,
            image_id=img_id,
            score=score,
        )

    def possible_printings(self, card: ApiCard, code: Optional[str] = None, said: Optional[str] = None) -> List[VariantCandidate]:
        """Printings of a card that the catalog possibly lacks: rarities other sources name for a code in doubt, and
        for a code without any known rarity the one the document says. Choices for the owner, never an answer."""
        found, doubts, code = [], self.doubts(), (code or "").strip().upper()
        for doubted, doubt in ([(code, doubts[code])] if code in doubts else [] if code else doubts.items()):
            if doubt.get("card_id") != card.id:
                continue
            known = [s for s in card.card_sets if s.set_code.strip().upper() == doubted]
            stated = normalize_rarity(said)
            missing = list(doubt.get("missing") or [])
            if code and doubt.get("kind") == "no_rarity" and rarities.find(stated) and stated not in missing:
                missing.append(stated)
            for rarity in missing:
                like = known[0] if known else ApiCardSet(set_name="", set_code=doubted, set_rarity=rarity)
                candidate = self._to_candidate(card, like)
                candidate.set_code, candidate.rarity, candidate.in_catalog = doubted, rarity, False
                candidate.variant_id = _variant_id_for(card, like, candidate.image_id, doubted, rarity)
                found.append(candidate)
        return found

    def _choices(self, record: ImportRecord, candidates: List[Tuple[ApiCard, ApiCardSet]]) -> List[VariantCandidate]:
        """The candidates and what their codes possibly have besides; the stated rarity first."""
        cards = {c.id: c for c, _ in candidates}
        choices = [self._to_candidate(c, s) for c, s in candidates if not rarities.is_junk(s.set_rarity)]
        known = {c.variant_id for c in choices}
        for card_id, code in dict.fromkeys((c.id, s.set_code.strip().upper()) for c, s in candidates):
            choices += [p for p in self.possible_printings(cards[card_id], code, record.rarity) if p.variant_id not in known]
        meant = matching_rarities(record.rarity, [c.rarity for c in choices]) if record.rarity else []
        return sorted(choices, key=lambda c: c.rarity not in meant) if meant else choices

    def _build_resolved(
        self,
        record: ImportRecord,
        card: ApiCard,
        card_set: Optional[ApiCardSet],
        set_code_override: Optional[str] = None,
        rarity_override: Optional[str] = None,
    ) -> ResolvedImportItem:
        set_code = set_code_override or (card_set.set_code if card_set else (record.set_code or ""))
        rarity = rarity_override or (card_set.set_rarity if card_set else normalize_rarity(record.rarity))
        if card_set is not None:
            img_id = record.image_id if record.image_id is not None else _variant_image_id(card, card_set)
            var_id = record.variant_id or _variant_id_for(
                card, card_set, img_id, set_code=set_code, rarity=rarity
            )
        else:
            img_id = record.image_id if record.image_id is not None else card.get_best_image_id()
            var_id = record.variant_id or printing_variant_id(card, set_code, rarity, img_id)

        return ResolvedImportItem(
            card_id=card.id,
            card_name=card.name,
            variant_id=var_id,
            set_code=set_code,
            rarity=rarity,
            image_id=img_id,
            quantity=record.quantity,
            condition=normalize_condition(record.condition),
            language=normalize_language(record.language),
            first_edition=record.first_edition,
            storage_location=record.storage_location,
            purchase_price=record.purchase_price,
            priced_quantity=record.priced_quantity,
            market_value=record.market_value,
            purchase_date=record.purchase_date,
            source_line=record.source_line,
        )

    def resolve_record(
        self, record: ImportRecord
    ) -> Union[ResolvedImportItem, AmbiguousImportItem, FailedImportRow]:
        """
        Resolve a canonical ImportRecord into a ResolvedImportItem, AmbiguousImportItem,
        or FailedImportRow using O(1) lookup indexes.
        """
        if record.quantity <= 0:
            return FailedImportRow(
                reason=f"Invalid quantity ({record.quantity}); must be > 0",
                source_line=record.source_line,
                row_index=record.row_index,
                raw_data=record.raw_data,
            )

        candidates: List[Tuple[ApiCard, ApiCardSet]] = []
        base_card: Optional[ApiCard] = None
        # A file of ours names the printing by code and id: its letters stay, whatever the catalog calls that code.
        written = (record.set_code or "").strip().upper() if record.allow_unlisted_variant and record.variant_id and record.rarity else ""

        # 1. Resolve card by explicit card_id or passcode
        if record.card_id is not None:
            base_card = self._lookup_card_by_id(record.card_id)
            if base_card is None:
                return FailedImportRow(
                    reason=f"Card ID {record.card_id} not found in database",
                    source_line=record.source_line,
                    row_index=record.row_index,
                    raw_data=record.raw_data,
                )
        elif record.passcode:
            base_card = self._lookup_by_passcode(record.passcode)

        # 2. Gather variant candidates
        if base_card is not None:
            candidates = [(base_card, s) for s in base_card.card_sets]
            # Exact variant_id shortcut if present
            if record.variant_id:
                vid_matches = [(c, s) for c, s in candidates if s.variant_id == record.variant_id]
                if len(vid_matches) == 1:
                    return self._build_resolved(record, vid_matches[0][0], vid_matches[0][1])

            if record.set_code:
                filtered = self._filter_by_set_code(candidates, record.set_code)
                if filtered:
                    candidates = filtered
                elif record.allow_unlisted_variant and record.rarity:
                    # Backup/scan restore for custom/legacy variant not in current API DB
                    return self._build_resolved(
                        record,
                        base_card,
                        None,
                        set_code_override=record.set_code.strip().upper(),
                        rarity_override=normalize_rarity(record.rarity),
                    )
                else:
                    return FailedImportRow(
                        reason=f"Set code '{record.set_code}' not found for card '{base_card.name}' (format-safe match)",
                        source_line=record.source_line,
                        row_index=record.row_index,
                        raw_data=record.raw_data,
                    )
        else:
            # No card_id/passcode -> try set_code, then prefix+number, then normalized name
            if record.set_code and "-" in record.set_code:
                candidates = self._lookup_set_code_candidates(record.set_code, name_hint=record.name)
            elif record.set_prefix and record.card_number:
                candidates = self._lookup_prefix_number_candidates(
                    record.set_prefix,
                    record.card_number,
                    record.language,
                    name_hint=record.name,
                    said=record.language_said,
                )
            elif record.set_name and record.card_number:
                inferred_prefix = self.infer_set_prefix(set_name=record.set_name)
                if inferred_prefix:
                    candidates = self._lookup_prefix_number_candidates(
                        inferred_prefix,
                        record.card_number,
                        record.language,
                        name_hint=record.name,
                        said=record.language_said,
                    )

            # Fallback to multilingual normalized card name lookup
            if not candidates and record.name:
                base_card = self._lookup_by_normalized_name(record.name)
                if base_card is not None:
                    candidates = [(base_card, s) for s in base_card.card_sets]
                    if record.set_code and "-" in record.set_code:
                        code_filtered = self._filter_by_set_code(candidates, record.set_code)
                        if code_filtered:
                            candidates = code_filtered
                        elif not written:
                            return FailedImportRow(
                                reason=f"Set code '{record.set_code}' not found for card '{base_card.name}' (format-safe match)",
                                source_line=record.source_line,
                                row_index=record.row_index,
                                raw_data=record.raw_data,
                            )
                    elif record.set_prefix:
                        pref_upper = record.set_prefix.strip().upper()
                        pref_filtered = [
                            (c, s)
                            for c, s in candidates
                            if s.set_code.strip().upper().startswith(f"{pref_upper}-")
                        ]
                        if pref_filtered:
                            candidates = pref_filtered
                    elif record.set_name:
                        sn_lower = record.set_name.strip().lower()
                        sn_filtered = [
                            (c, s)
                            for c, s in candidates
                            if s.set_name and (sn_lower in s.set_name.lower() or s.set_name.lower() in sn_lower)
                        ]
                        if sn_filtered:
                            candidates = sn_filtered

        candidates = _dedupe_variant_pairs(candidates)

        if written and not any(s.set_code.strip().upper() == written for _, s in candidates):
            cards = {c.id: c for c, _ in candidates} or ({base_card.id: base_card} if base_card else {})
            if len(cards) == 1:
                return self._build_resolved(record, next(iter(cards.values())), None, set_code_override=written,
                                            rarity_override=normalize_rarity(record.rarity))

        if not candidates:
            if base_card is not None and record.allow_unlisted_variant and record.set_code and record.rarity:
                return self._build_resolved(
                    record,
                    base_card,
                    None,
                    set_code_override=record.set_code.strip().upper(),
                    rarity_override=normalize_rarity(record.rarity),
                )
            ident = record.set_code or record.name or record.passcode or str(record.card_id or "")
            return FailedImportRow(
                reason=f"No matching card or variant found for '{ident}'",
                source_line=record.source_line,
                row_index=record.row_index,
                raw_data=record.raw_data,
            )

        every = candidates
        candidates = [(c, s) for c, s in candidates if not rarities.is_junk(s.set_rarity)]
        if not candidates and not (record.allow_unlisted_variant and base_card is not None and record.set_code and record.rarity):
            code = every[0][1].set_code
            choices = self._choices(record, every)
            if choices:
                return AmbiguousImportItem(record=record, candidates=choices, source_line=record.source_line,
                                           reason=f"The catalog does not know the rarity of {code} yet")
            return FailedImportRow(reason=f"The rarity of {code} is not known yet", source_line=record.source_line,
                                   row_index=record.row_index, raw_data=record.raw_data)

        # 3. Narrow candidates by rarity
        if record.rarity:
            rarity_filtered = self._filter_by_rarity(candidates, record.rarity)
            if rarity_filtered:
                candidates = rarity_filtered
            elif record.allow_unlisted_variant and base_card is not None and record.set_code:
                return self._build_resolved(
                    record,
                    base_card,
                    None,
                    set_code_override=record.set_code.strip().upper(),
                    rarity_override=normalize_rarity(record.rarity),
                )
            else:
                return AmbiguousImportItem(
                    record=record,
                    candidates=self._choices(record, candidates),
                    reason=f"Rarity '{record.rarity}' did not match any candidate variant cleanly",
                    source_line=record.source_line,
                )

        # 4. Narrow candidates by image_id (alt-art disambiguation)
        if record.image_id is not None:
            img_filtered = self._filter_by_image_id(candidates, record.image_id)
            if img_filtered:
                candidates = img_filtered
            elif len(candidates) == 1 and record.allow_unlisted_variant:
                # Preserve explicit alt-art image_id from backup/scan
                return self._build_resolved(record, candidates[0][0], candidates[0][1])

        # 5. Final decision: never silently guess when multiple distinct variants remain
        choices = self._choices(record, candidates)
        if not record.rarity and not record.variant_id and any(not c.in_catalog for c in choices):
            return AmbiguousImportItem(record=record, candidates=choices, source_line=record.source_line,
                                       reason=f"The catalog possibly does not know every rarity of {candidates[0][1].set_code}")
        if len(candidates) == 1:
            return self._build_resolved(record, candidates[0][0], candidates[0][1])

        return AmbiguousImportItem(
            record=record,
            candidates=choices,
            reason=f"Multiple matching variants ({len(candidates)}) require disambiguation (alt-art, rarity, or set format)",
            source_line=record.source_line,
        )

    # ------------------------------------------------------------------
    # Shared PricingService Resolution (replaces O(N) scans)
    # ------------------------------------------------------------------

    def infer_pricing_set_code(self, parsed_info: Dict[str, Any]) -> str:
        """Infer a full set code from Cardmarket HTML card_info using the cached set-name index."""
        card_info = parsed_info.get("card_info", {})
        number = card_info.get("number", "").strip()
        printed_in = card_info.get("printed_in", "").strip()
        url = card_info.get("url", "").strip()

        if not number:
            return ""
        if "-" in number:
            return number

        prefix = self.infer_set_prefix(set_name=printed_in, url=url)
        if prefix:
            return f"{prefix}-EN{number}" if number.isdigit() and len(number) <= 3 else f"{prefix}-{number}"
        return number

    def resolve_pricing_variant(
        self, parsed_info: Dict[str, Any]
    ) -> Tuple[Optional[str], Optional[str], List[ApiCardSet]]:
        """
        Resolve Cardmarket parsed HTML metadata to (card_id, variant_id, candidates_list)
        using O(1) lookup indexes instead of O(N) _cards_cache scans.
        """
        card_info = parsed_info.get("card_info", {})
        title = card_info.get("title", "")
        rarity = card_info.get("rarity", "")
        printed_in = card_info.get("printed_in", "")
        url = card_info.get("url", "")

        target_set_code = self.infer_pricing_set_code(parsed_info)
        card_info["target_set_code"] = target_set_code

        clean_name = re.sub(r"\s*\(V\.\d+(?:\s*-\s*[^\)]+)?\)", "", title)
        clean_name = re.split(r"\s*-\s*YGO Singles", clean_name)[0].strip()

        api_card: Optional[ApiCard] = None

        # 1. Primary O(1) lookup by exact / format-safe set code
        if target_set_code and "-" in target_set_code:
            hits = self._lookup_set_code_candidates(target_set_code, name_hint=clean_name or None)
            if hits:
                api_card = hits[0][0]

        # 2. Fallback O(1) lookup by normalized card name
        if api_card is None and clean_name:
            api_card = self._lookup_by_normalized_name(clean_name)
            if api_card is None:
                stripped = re.sub(
                    r"\s*\([^\)]+(?:Rare|Common|Ultimate|Ghost|Prismatic)\)",
                    "",
                    title,
                    flags=re.IGNORECASE,
                ).strip()
                stripped = re.split(r"\s*-\s*YGO Singles", stripped)[0].strip()
                if stripped:
                    api_card = self._lookup_by_normalized_name(stripped)
            if api_card is None and " - " in clean_name:
                parts = clean_name.split(" - ")
                for i in range(len(parts), 0, -1):
                    candidate_name = " - ".join(parts[:i]).strip()
                    api_card = self._lookup_by_normalized_name(candidate_name)
                    if api_card is not None:
                        break

        if api_card is None:
            return None, None, []

        card_id = str(api_card.id)
        scored_variants: List[Tuple[float, ApiCardSet]] = []

        url_slug = ""
        if url and "/" in url:
            parts = url.rstrip("/").split("/")
            if len(parts) >= 2:
                url_slug = parts[-2].replace("-", " ").lower()

        def is_meant(v: ApiCardSet) -> bool:
            return v.set_rarity in matching_rarities(rarity, [s.set_rarity for s in api_card.card_sets if s.set_code == v.set_code])

        printings = [v for v in api_card.card_sets if not rarities.is_junk(v.set_rarity)]
        for v in printings:
            score = 0.0

            if target_set_code:
                n_clean = target_set_code.lower().strip()
                vc_clean = v.set_code.lower().strip()
                if n_clean == vc_clean:
                    score += 50.0
                elif normalize_set_code_format_safe(target_set_code) == normalize_set_code_format_safe(v.set_code):
                    score += 45.0
                elif n_clean in vc_clean or vc_clean in n_clean:
                    if vc_clean.endswith(n_clean) or n_clean.endswith(vc_clean):
                        score += 35.0
                    else:
                        score += 20.0

            set_name_score = 0.0
            if printed_in and v.set_name:
                set_name_score = max(set_name_score, _name_similarity(printed_in, v.set_name))
            if url_slug and v.set_name:
                set_name_score = max(set_name_score, _name_similarity(url_slug, v.set_name))
            score += set_name_score * 40.0

            if rarity and is_meant(v):
                score += 30.0

            if score > 0:
                scored_variants.append((score, v))

        scored_variants.sort(key=lambda x: x[0], reverse=True)
        if not scored_variants:
            return card_id, None, printings

        top_score = scored_variants[0][0]
        top_candidates = [v for s, v in scored_variants if s == top_score]

        if rarity and not any(map(is_meant, top_candidates)):
            return card_id, None, top_candidates  # its price belongs to a printing the catalog does not know

        if len(top_candidates) == 1 and top_score >= 40.0:
            v = top_candidates[0]
            return card_id, _variant_id_for(api_card, v), top_candidates

        return card_id, None, top_candidates
