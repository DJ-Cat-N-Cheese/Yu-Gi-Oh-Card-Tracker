import difflib
import heapq
import re
import unicodedata
from dataclasses import dataclass, field
from typing import Dict, Iterable, List, Optional, Sequence, Set, Tuple, Union

from src.core.models import ApiCard, Collection, CollectionCard
from src.core.utils import normalize_set_code, normalize_set_code_format_safe

try:
    from rapidfuzz import fuzz as _rf_fuzz
    from rapidfuzz import process as _rf_process
    HAS_RAPIDFUZZ = True
except ImportError:
    _rf_fuzz = None
    _rf_process = None
    HAS_RAPIDFUZZ = False


_EXTRA_CHAR_MAP = str.maketrans({
    "ß": "ss",
    "ẞ": "ss",
    "ø": "o",
    "Ø": "o",
    "æ": "ae",
    "Æ": "ae",
    "œ": "oe",
    "Œ": "oe",
    "ł": "l",
    "Ł": "l",
    "đ": "d",
    "Đ": "d",
})

_NON_ALNUM_RE = re.compile(r"[^a-z0-9]+")
_SET_CODE_LIKE_RE = re.compile(r"^[A-Z0-9]{2,6}-[A-Z0-9]{2,8}$")


def fold_search_text(text: str) -> str:
    """
    Unicode/diacritic-folding normalizer for multilingual search.
    Maps e.g. 'Blauäugiger w. Drache' -> 'blauaugiger w drache',
    'Blue-Eyes White Dragon' -> 'blue eyes white dragon'.
    """
    if not text:
        return ""
    translated = text.translate(_EXTRA_CHAR_MAP)
    decomposed = unicodedata.normalize("NFKD", translated)
    stripped = "".join(ch for ch in decomposed if unicodedata.category(ch) != "Mn")
    return _NON_ALNUM_RE.sub(" ", stripped.lower()).strip()


def _trigrams(text: str) -> Set[str]:
    padded = f"  {text} "
    return {padded[i : i + 3] for i in range(len(padded) - 2)}


@dataclass
class StorageHitInfo:
    storage_location: Optional[str]
    storage_position: Optional[str]
    quantity: int
    set_code: str
    rarity: str
    language: str
    condition: str
    first_edition: bool
    variant_id: str


@dataclass
class SearchHit:
    card_id: int
    api_card: ApiCard
    score: float
    match_field: str
    matched_text: str = ""
    matched_language: Optional[str] = None
    owned_quantity: int = 0
    storage_locations: List[StorageHitInfo] = field(default_factory=list)


class SearchService:
    """
    Unified, pure-Python indexed multilingual fuzzy search engine.
    Supports instant (<50ms on 13k+ cards) typo-tolerant search across:
      - Card names in all loaded languages (with Unicode/diacritic folding)
      - 8-digit passcodes (including alt-art image IDs)
      - Exact, format-safe, and normalized set codes
      - Archetypes and rarities
      - Owned storage locations and storage positions (when a Collection is supplied)
      - Optional card type / description fallback
    """

    def __init__(self, ygo_service_ref=None, use_default_ygo_service: bool = False):
        self._ygo_service = ygo_service_ref
        self._use_default_ygo_service = use_default_ygo_service
        self._source_fingerprint: Optional[Tuple] = None
        self._primary_language: str = "en"

        # Indexed structures
        self._cards_by_id: Dict[int, ApiCard] = {}
        self._name_strings: List[str] = []
        self._name_meta: List[Tuple[int, str, str]] = []  # (card_id, lang, original_name)
        self._exact_folded_name: Dict[str, List[Tuple[int, str, str]]] = {}
        self._passcode_map: Dict[str, int] = {}
        self._exact_set_code_map: Dict[str, List[Tuple[int, str]]] = {}
        self._set_code_keys: List[str] = []
        self._format_safe_set_code_map: Dict[str, List[Tuple[int, str]]] = {}
        self._norm_set_code_map: Dict[str, List[Tuple[int, str]]] = {}
        self._set_prefix_map: Dict[str, List[Tuple[int, str]]] = {}
        self._archetype_map: Dict[str, List[int]] = {}
        self._archetype_keys: List[str] = []
        self._rarity_map: Dict[str, List[int]] = {}
        self._rarity_keys: List[str] = []
        self._type_and_desc: List[Tuple[int, str, str]] = []  # (card_id, type_folded, desc_folded)
        self._trigram_index: Optional[Dict[str, List[int]]] = None

    def build_index(
        self,
        cards_or_by_lang: Union[Sequence[ApiCard], Dict[str, Sequence[ApiCard]]],
        primary_language: str = "en",
        extra_names: Optional[Dict[int, Dict[str, str]]] = None,
    ) -> None:
        """
        Builds search indexes from either a single list of ApiCard objects or a
        mapping of {language_code: [ApiCard, ...]} plus optional extra multilingual names.
        """
        self._primary_language = (primary_language or "en").lower()
        self._source_fingerprint = None
        self._trigram_index = None

        if isinstance(cards_or_by_lang, dict):
            cards_by_lang: Dict[str, Sequence[ApiCard]] = {
                k.lower(): v for k, v in cards_or_by_lang.items() if v
            }
        else:
            cards_by_lang = {self._primary_language: list(cards_or_by_lang)}

        cards_by_id: Dict[int, ApiCard] = {}
        name_strings: List[str] = []
        name_meta: List[Tuple[int, str, str]] = []
        exact_folded_name: Dict[str, List[Tuple[int, str, str]]] = {}
        passcode_map: Dict[str, int] = {}
        exact_set_code_map: Dict[str, List[Tuple[int, str]]] = {}
        format_safe_set_code_map: Dict[str, List[Tuple[int, str]]] = {}
        norm_set_code_map: Dict[str, List[Tuple[int, str]]] = {}
        set_prefix_map: Dict[str, List[Tuple[int, str]]] = {}
        archetype_map: Dict[str, List[int]] = {}
        rarity_map: Dict[str, List[int]] = {}
        type_and_desc: List[Tuple[int, str, str]] = []

        # Order languages so primary_language is registered first
        ordered_langs = []
        if self._primary_language in cards_by_lang:
            ordered_langs.append(self._primary_language)
        for lang in cards_by_lang:
            if lang not in ordered_langs:
                ordered_langs.append(lang)

        seen_name_pairs: Set[Tuple[int, str]] = set()
        seen_set_entries: Set[Tuple[int, str]] = set()
        seen_rarity_pairs: Set[Tuple[int, str]] = set()
        seen_archetype_pairs: Set[Tuple[int, str]] = set()

        def _register_name(card_id: int, lang: str, original_name: str) -> None:
            folded = fold_search_text(original_name)
            if not folded:
                return
            dedup_key = (card_id, folded)
            if dedup_key in seen_name_pairs:
                return
            seen_name_pairs.add(dedup_key)
            name_strings.append(folded)
            name_meta.append((card_id, lang, original_name))
            exact_folded_name.setdefault(folded, []).append((card_id, lang, original_name))

        for lang in ordered_langs:
            for card in cards_by_lang[lang]:
                is_new_card = card.id not in cards_by_id
                if is_new_card:
                    cards_by_id[card.id] = card
                    if card.id is not None and card.id >= 0:
                        passcode_map.setdefault(f"{card.id:08d}", card.id)
                    if card.card_images:
                        for img in card.card_images:
                            if img.id is not None and img.id >= 0:
                                passcode_map.setdefault(f"{img.id:08d}", card.id)
                    type_and_desc.append(
                        (card.id, fold_search_text(card.type or ""), fold_search_text(card.desc or ""))
                    )

                _register_name(card.id, lang, card.name)

                if card.archetype:
                    arch_folded = fold_search_text(card.archetype)
                    if arch_folded and (card.id, arch_folded) not in seen_archetype_pairs:
                        seen_archetype_pairs.add((card.id, arch_folded))
                        archetype_map.setdefault(arch_folded, []).append(card.id)

                if card.card_sets:
                    for card_set in card.card_sets:
                        if card_set.set_code:
                            code_upper = card_set.set_code.strip().upper()
                            if code_upper and (card.id, code_upper) not in seen_set_entries:
                                seen_set_entries.add((card.id, code_upper))
                                exact_set_code_map.setdefault(code_upper, []).append((card.id, code_upper))

                                fmt_key = normalize_set_code_format_safe(code_upper)
                                if fmt_key:
                                    format_safe_set_code_map.setdefault(fmt_key, []).append((card.id, code_upper))

                                norm_key = normalize_set_code(code_upper).upper()
                                if norm_key:
                                    norm_set_code_map.setdefault(norm_key, []).append((card.id, code_upper))

                                prefix = code_upper.split("-", 1)[0]
                                if prefix:
                                    set_prefix_map.setdefault(prefix, []).append((card.id, code_upper))

                        if card_set.set_rarity:
                            rar_folded = fold_search_text(card_set.set_rarity)
                            if rar_folded and (card.id, rar_folded) not in seen_rarity_pairs:
                                seen_rarity_pairs.add((card.id, rar_folded))
                                rarity_map.setdefault(rar_folded, []).append(card.id)

        if extra_names:
            for card_id, lang_map in extra_names.items():
                if card_id not in cards_by_id:
                    continue
                for lang, localized_name in lang_map.items():
                    _register_name(card_id, lang.lower(), localized_name)

        self._cards_by_id = cards_by_id
        self._name_strings = name_strings
        self._name_meta = name_meta
        self._exact_folded_name = exact_folded_name
        self._passcode_map = passcode_map
        self._exact_set_code_map = exact_set_code_map
        self._set_code_keys = list(exact_set_code_map.keys())
        self._format_safe_set_code_map = format_safe_set_code_map
        self._norm_set_code_map = norm_set_code_map
        self._set_prefix_map = set_prefix_map
        self._archetype_map = archetype_map
        self._archetype_keys = list(archetype_map.keys())
        self._rarity_map = rarity_map
        self._rarity_keys = list(rarity_map.keys())
        self._type_and_desc = type_and_desc

    def _resolve_ygo_service(self, ygo_service_ref=None):
        if ygo_service_ref is not None:
            return ygo_service_ref
        if self._ygo_service is not None:
            return self._ygo_service
        if self._use_default_ygo_service:
            from src.services.ygo_api import ygo_service
            self._ygo_service = ygo_service
            return self._ygo_service
        return None

    def sync_from_ygo_service(self, ygo_service_ref=None, primary_language: str = "en") -> None:
        """
        Ensures the search index is up-to-date with all loaded languages in YugiohService.
        Rebuilds only when the underlying cached card lists change.
        """
        svc = self._resolve_ygo_service(ygo_service_ref)
        if svc is None:
            return
        cache = getattr(svc, "_cards_cache", None)
        if not cache:
            return

        lang_key = (primary_language or "en").lower()
        fingerprint = (
            lang_key,
            tuple(sorted((lang, id(cards), len(cards)) for lang, cards in cache.items())),
        )
        if fingerprint == self._source_fingerprint and self._cards_by_id:
            return

        self.build_index(cache, primary_language=lang_key)
        self._source_fingerprint = fingerprint

    def _ensure_trigram_index(self) -> Dict[str, List[int]]:
        if self._trigram_index is None:
            idx: Dict[str, List[int]] = {}
            for i, name in enumerate(self._name_strings):
                for tri in _trigrams(name):
                    idx.setdefault(tri, []).append(i)
            self._trigram_index = idx
        return self._trigram_index

    def _fuzzy_name_matches(self, q_folded: str, limit: int, score_cutoff: float = 60.0) -> List[Tuple[int, float]]:
        """
        Returns list of (name_index, ratio_0_to_100) using rapidfuzz when available,
        or a trigram-pruned difflib fallback when rapidfuzz is absent.
        """
        if not self._name_strings or not q_folded:
            return []

        if HAS_RAPIDFUZZ and _rf_process is not None and _rf_fuzz is not None:
            raw_matches = _rf_process.extract(
                q_folded,
                self._name_strings,
                scorer=_rf_fuzz.WRatio,
                limit=limit,
                score_cutoff=score_cutoff,
            )
            return [(idx, float(score)) for _, score, idx in raw_matches]

        # Pure-Python difflib fallback with trigram candidate narrowing for <50ms on 13k+ cards
        tri_index = self._ensure_trigram_index()
        q_tris = _trigrams(q_folded)
        candidate_counts: Dict[int, int] = {}
        for tri in q_tris:
            for idx in tri_index.get(tri, ()):
                candidate_counts[idx] = candidate_counts.get(idx, 0) + 1

        if not candidate_counts:
            return []

        # Score top candidates by trigram overlap
        top_candidates = sorted(candidate_counts.items(), key=lambda kv: kv[1], reverse=True)[:400]
        scored: List[Tuple[int, float]] = []
        q_tokens = q_folded.split()
        for idx, _ in top_candidates:
            candidate = self._name_strings[idx]
            ratio = difflib.SequenceMatcher(None, q_folded, candidate).ratio() * 100.0
            # Also reward token-level partial matches (like WRatio)
            if len(q_tokens) >= 1:
                cand_tokens = candidate.split()
                if cand_tokens:
                    best_token_avg = sum(
                        max(difflib.SequenceMatcher(None, qt, ct).ratio() for ct in cand_tokens)
                        for qt in q_tokens
                    ) / len(q_tokens) * 100.0
                    ratio = max(ratio, best_token_avg * 0.95)
            if ratio >= score_cutoff:
                scored.append((idx, ratio))

        scored.sort(key=lambda item: item[1], reverse=True)
        return scored[:limit]

    @staticmethod
    def _build_collection_lookup(collection: Optional[Collection]) -> Dict[int, CollectionCard]:
        if not collection:
            return {}
        return {c.card_id: c for c in collection.cards}

    @staticmethod
    def _extract_ownership(c_card: Optional[CollectionCard]) -> Tuple[int, List[StorageHitInfo]]:
        if not c_card:
            return 0, []
        total = 0
        locs: List[StorageHitInfo] = []
        for variant in c_card.variants:
            for entry in variant.entries:
                if entry.quantity <= 0:
                    continue
                total += entry.quantity
                locs.append(
                    StorageHitInfo(
                        storage_location=entry.storage_location,
                        storage_position=entry.storage_position,
                        quantity=entry.quantity,
                        set_code=variant.set_code,
                        rarity=variant.rarity,
                        language=entry.language,
                        condition=entry.condition,
                        first_edition=entry.first_edition,
                        variant_id=variant.variant_id,
                    )
                )
        return total, locs

    def search(
        self,
        query: str,
        collection: Optional[Collection] = None,
        limit: Optional[int] = 100,
        include_description: bool = True,
        primary_language: str = "en",
    ) -> List[SearchHit]:
        """
        Executes a ranked multilingual fuzzy search across all indexed fields.
        """
        if self._ygo_service is not None or self._use_default_ygo_service:
            self.sync_from_ygo_service(self._ygo_service, primary_language=primary_language)

        raw_query = (query or "").strip()
        if not raw_query or not self._cards_by_id:
            return []

        q_upper = raw_query.upper()
        q_folded = fold_search_text(raw_query)
        q_tokens = q_folded.split() if q_folded else []

        # card_id -> (score, match_field, matched_text, matched_lang)
        best_by_card: Dict[int, Tuple[float, str, str, Optional[str]]] = {}

        def _record(card_id: int, score: float, field_name: str, matched_text: str, lang: Optional[str] = None) -> None:
            existing = best_by_card.get(card_id)
            if existing is None or score > existing[0]:
                best_by_card[card_id] = (score, field_name, matched_text, lang)

        # 1. Passcode exact lookup (digits, up to 8 chars)
        is_exact_identifier = False
        if raw_query.isdigit() and 4 <= len(raw_query) <= 10:
            padded = raw_query.zfill(8)
            cid = self._passcode_map.get(padded)
            if cid is not None:
                _record(cid, 1000.0, "passcode", padded)
                is_exact_identifier = True

        # 2. Set code lookups (exact -> format-safe -> region-stripped normalized -> prefix)
        exact_set_hits = self._exact_set_code_map.get(q_upper)
        if exact_set_hits:
            is_exact_identifier = True
            for cid, code in exact_set_hits:
                _record(cid, 980.0, "set_code", code)

        if "-" in q_upper:
            fmt_key = normalize_set_code_format_safe(q_upper)
            if fmt_key:
                for cid, code in self._format_safe_set_code_map.get(fmt_key, ()):
                    _record(cid, 940.0, "set_code", code)
                    if _SET_CODE_LIKE_RE.match(q_upper):
                        is_exact_identifier = True

            norm_key = normalize_set_code(q_upper).upper()
            if norm_key:
                for cid, code in self._norm_set_code_map.get(norm_key, ()):
                    _record(cid, 900.0, "set_code", code)

        # Exact set prefix (e.g. "LOB", "RA01")
        if q_upper in self._set_prefix_map:
            for cid, code in self._set_prefix_map[q_upper]:
                _record(cid, 780.0, "set_code", code)
        elif "-" in q_upper and not exact_set_hits:
            # Partial set code prefix (e.g. "LOB-EN")
            prefix = q_upper.split("-", 1)[0]
            for cid, code in self._set_prefix_map.get(prefix, ()):
                if q_upper in code:
                    _record(cid, 760.0, "set_code", code)
        elif not is_exact_identifier and len(q_upper) >= 3 and any(ch.isdigit() for ch in q_upper):
            # Set code suffix/substring (e.g. "EN001", "G001")
            for code in self._set_code_keys:
                if q_upper in code:
                    for cid, exact_c in self._exact_set_code_map[code]:
                        _record(cid, 740.0, "set_code", exact_c)

        # 3. Collection storage location & position search (when collection is provided)
        owned_lookup = self._build_collection_lookup(collection)
        if owned_lookup and q_folded:
            for cid, c_card in owned_lookup.items():
                if cid not in self._cards_by_id:
                    continue
                for variant in c_card.variants:
                    for entry in variant.entries:
                        if entry.quantity <= 0:
                            continue
                        loc_folded = fold_search_text(entry.storage_location or "")
                        pos_folded = fold_search_text(entry.storage_position or "")
                        combined_storage = f"{loc_folded} {pos_folded}".strip()

                        if pos_folded and (q_folded == pos_folded or q_folded in pos_folded):
                            score = 860.0 if q_folded == pos_folded else 790.0
                            _record(cid, score, "storage", f"{entry.storage_location or ''} {entry.storage_position or ''}".strip())
                        elif loc_folded and (q_folded == loc_folded or q_folded in loc_folded):
                            score = 850.0 if q_folded == loc_folded else 770.0
                            _record(cid, score, "storage", entry.storage_location or "")
                        elif combined_storage and q_tokens and all(tok in combined_storage for tok in q_tokens):
                            _record(cid, 780.0, "storage", f"{entry.storage_location or ''} {entry.storage_position or ''}".strip())

        # Skip expensive fuzzy/desc scans if the query was an exact passcode or full set code match
        if not is_exact_identifier and q_folded:
            # 4. Exact folded name match (O(1))
            for cid, lang, orig_name in self._exact_folded_name.get(q_folded, ()):
                _record(cid, 960.0, "name", orig_name, lang)

            # 5. Substring / token name matches (very fast in C-level Python loop: ~1ms on 13.5k)
            exact_substring_count = 0
            for i, folded_name in enumerate(self._name_strings):
                if q_folded in folded_name:
                    cid, lang, orig_name = self._name_meta[i]
                    if folded_name.startswith(q_folded):
                        score = 920.0 - min(20.0, (len(folded_name) - len(q_folded)) * 0.4)
                    else:
                        score = 850.0 - min(20.0, (len(folded_name) - len(q_folded)) * 0.3)
                    _record(cid, score, "name", orig_name, lang)
                    exact_substring_count += 1
                elif len(q_tokens) > 1 and all(tok in folded_name for tok in q_tokens):
                    cid, lang, orig_name = self._name_meta[i]
                    _record(cid, 820.0, "name", orig_name, lang)
                    exact_substring_count += 1

            # 6. Fuzzy name matches (for typos like "Blue Eys" or diacritic/spelling drift)
            # Short-circuit when exact/substring hits already fill the requested limit.
            fuzzy_target = limit if limit is not None else 50
            if len(q_folded) >= 3 and exact_substring_count < fuzzy_target:
                fuzzy_limit = max(limit or 100, 60)
                fuzzy_cutoff = 65.0 if exact_substring_count == 0 else 78.0
                for idx, ratio in self._fuzzy_name_matches(q_folded, limit=fuzzy_limit, score_cutoff=fuzzy_cutoff):
                    cid, lang, orig_name = self._name_meta[idx]
                    score = 600.0 + (ratio * 2.0)  # 720..800
                    _record(cid, score, "name", orig_name, lang)

            # 7. Archetype matches
            if q_folded in self._archetype_map:
                for cid in self._archetype_map[q_folded]:
                    _record(cid, 750.0, "archetype", self._cards_by_id[cid].archetype or q_folded)
            elif len(q_folded) >= 3:
                for arch_key in self._archetype_keys:
                    if q_folded in arch_key:
                        for cid in self._archetype_map[arch_key]:
                            _record(cid, 700.0, "archetype", self._cards_by_id[cid].archetype or arch_key)

            # 8. Rarity matches
            if q_folded in self._rarity_map:
                for cid in self._rarity_map[q_folded]:
                    _record(cid, 680.0, "rarity", raw_query)
            elif len(q_folded) >= 3:
                for rar_key in self._rarity_keys:
                    if q_folded in rar_key:
                        for cid in self._rarity_map[rar_key]:
                            _record(cid, 620.0, "rarity", rar_key)

            # 9. Card type / description fallback (skip when limit is already filled by higher-tier hits)
            if include_description and len(q_folded) >= 3 and (limit is None or exact_substring_count < limit):
                for cid, type_f, desc_f in self._type_and_desc:
                    if cid in best_by_card:
                        continue
                    if q_folded in type_f:
                        _record(cid, 420.0, "type", self._cards_by_id[cid].type)
                    elif q_folded in desc_f:
                        _record(cid, 350.0, "description", raw_query)

        # Select top candidates before materializing SearchHit objects
        def _rank_key(item: Tuple[int, Tuple[float, str, str, Optional[str]]]) -> Tuple[float, int, str]:
            cid, (score, _f, _mt, _lang) = item
            c_card = owned_lookup.get(cid)
            owned_qty = c_card.total_quantity if c_card else 0
            return (-score, -owned_qty, self._cards_by_id[cid].name.lower())

        if limit is not None and len(best_by_card) > limit:
            selected_items = heapq.nsmallest(limit, best_by_card.items(), key=_rank_key)
        else:
            selected_items = sorted(best_by_card.items(), key=_rank_key)

        hits: List[SearchHit] = []
        for cid, (score, field_name, matched_text, lang) in selected_items:
            api_card = self._cards_by_id[cid]
            owned_qty, storage_locs = self._extract_ownership(owned_lookup.get(cid))
            hits.append(
                SearchHit(
                    card_id=cid,
                    api_card=api_card,
                    score=score,
                    match_field=field_name,
                    matched_text=matched_text,
                    matched_language=lang,
                    owned_quantity=owned_qty,
                    storage_locations=storage_locs,
                )
            )

        return hits

    def search_card_scores(
        self,
        query: str,
        collection: Optional[Collection] = None,
        include_description: bool = True,
        primary_language: str = "en",
    ) -> Dict[int, float]:
        """Convenience helper returning {card_id: score} for UI filter integration."""
        hits = self.search(
            query=query,
            collection=collection,
            limit=None,
            include_description=include_description,
            primary_language=primary_language,
        )
        return {h.card_id: h.score for h in hits}


search_service = SearchService(use_default_ygo_service=True)
