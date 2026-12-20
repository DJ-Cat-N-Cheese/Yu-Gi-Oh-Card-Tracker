"""
Reusable NiceGUI Non-Blocking Uncertainty Review Queue Component.

Mounts standalone in any tab, drawer, or panel for both `src/ui/scan.py`
and `src/ui/import_tools.py` (#546) without duplicating UI or queue logic.
"""

from __future__ import annotations

import asyncio
import base64
import inspect
import logging
import math
import os
import re
from typing import Any, Callable, Dict, List, Optional, Sequence, Set, Tuple

from nicegui import ui, run

from src.core.constants import CARD_CONDITIONS
from src.services.review_queue import (
    REASON_AMBIGUOUS_ART,
    REASON_AMBIGUOUS_RARITY,
    REASON_AMBIGUOUS_VARIANT,
    REASON_LABELS,
    REASON_LOW_CONFIDENCE,
    REASON_UNMATCHED_IMPORT,
    ReviewCandidate,
    ReviewGroup,
    ReviewItem,
    ReviewQueueService,
    ReviewResolution,
    has_unresolved_rarity_or_printing,
)
from src.services.ygo_api import ygo_service
from src.services import review_artwork
from src.services.review_catalog import recommended_edition, recommended_index, review_options
from src.services.scanner.finish_evidence import concrete_rarity, current_printings, for_code

logger = logging.getLogger(__name__)

EDITABLE_TAG_NAMES = frozenset({"input", "textarea", "select", "option"})

FILTER_CHIPS: List[Tuple[str, str]] = [
    ("all", "All"),
    (REASON_AMBIGUOUS_RARITY, "Rarity"),
    (REASON_AMBIGUOUS_ART, "Alt-Art"),
    (REASON_AMBIGUOUS_VARIANT, "Variant"),
    (REASON_LOW_CONFIDENCE, "Low Confidence"),
    ("import", "Import"),
]


def is_editable_target(tag_name: Optional[str], is_contenteditable: bool = False) -> bool:
    """Returns True if keyboard focus is inside an editable form or contenteditable element."""
    if is_contenteditable:
        return True
    if not tag_name:
        return False
    return str(tag_name).strip().lower() in EDITABLE_TAG_NAMES


def resolve_keyboard_action(
    key: str,
    *,
    target_tag: Optional[str] = None,
    is_contenteditable: bool = False,
    ctrl_key: bool = False,
    meta_key: bool = False,
    alt_key: bool = False,
    focused_item: Optional[ReviewItem] = None,
) -> Optional[Tuple[str, Any]]:
    """
    Pure-Python keyboard shortcut resolver mirroring the browser input-focus guard.

    Returns (action_name, payload) or None if the key must be ignored.
    """
    if is_editable_target(target_tag, is_contenteditable=is_contenteditable):
        return None
    if ctrl_key or meta_key or alt_key:
        return None

    k = str(key or "")
    if k in {"1", "2", "3", "4", "5"}:
        return ("pick_candidate", int(k) - 1)
    if k == "Enter":
        # Never allow Enter to silently accept unresolved rarity/art/variant printings
        if focused_item is not None and has_unresolved_rarity_or_printing(focused_item):
            return None
        return ("accept_top", 0)
    if k in {"s", "S"}:
        return ("skip", None)
    if k == "Delete":
        return ("discard", None)
    if k in {"z", "Z"}:
        return ("undo", None)
    if k in {"j", "J", "ArrowDown"}:
        return ("nav_next", 1)
    if k in {"k", "K", "ArrowUp"}:
        return ("nav_prev", -1)
    return None


REVIEW_QUEUE_CSS_JS = """
<style>
.oy-review-panel {
    color: #f5f2fb;
}
.oy-review-touch {
    min-height: 44px !important;
    min-width: 44px !important;
}
.oy-review-panel button:focus-visible,
.oy-review-panel [tabindex]:focus-visible,
.oy-review-panel input:focus-visible,
.oy-review-panel select:focus-visible {
    outline: 2px solid #b491ff !important;
    outline-offset: 2px !important;
}
.oy-review-frame {
    display: block;
    padding: 0;
    border: 0;
    background: transparent;
    cursor: zoom-in;
    width: fit-content;
    max-width: 100%;
    overflow: hidden;
    border-radius: 0.5rem;
}
.oy-review-frame img {
    display: block;
    width: auto;
    max-width: 100%;
    height: auto;
    max-height: 390px;
}
.oy-print-hero, .oy-print-option {
    display: flex;
    width: 100%;
    align-items: center;
    gap: 12px;
    border-radius: 12px;
    text-align: left;
    color: #f5f2fb;
    overflow-wrap: anywhere;
}
.oy-print-hero {
    padding: 12px;
    border: 1px solid #695490;
    background: linear-gradient(110deg, #332751, #201e36);
}
.oy-print-option {
    padding: 8px 10px;
    background: #1b2233;
    border: 1px solid #404961;
    cursor: pointer;
}
.oy-print-option:hover { background: #302844; border-color: #ba9af5; }
.oy-print-art {
    position: relative;
    flex: none;
    width: 46px;
    aspect-ratio: 59/86;
    background: #101522;
    border-radius: 4px;
    overflow: hidden;
    display: grid;
    place-items: center;
}
/* Let the controls wrap under both photos together, even inside a narrow panel. */
.oy-review-pair {
    display: grid;
    grid-template-columns: repeat(2, minmax(0, 1fr));
    align-items: start;
    gap: 8px;
    flex: 2 1 400px;
    min-width: 0;
}
.oy-review-actions { flex: 1 1 238px; min-width: 0; }
.oy-review-reference .oy-print-art {
    width: 100%;
    max-width: 268px;
    border-radius: 8px;
}
.oy-review-pair .oy-review-frame img { width: 100%; object-fit: contain; }
.oy-review-reference:has(img:not([hidden])) .oy-no-art,
.oy-review-reference:not(:has(img:not([hidden]))) .oy-art-note { display: none; }
.oy-print-art img { position: absolute; width: 100%; height: 100%; object-fit: contain; }
.oy-review-item-row {
    min-height: 48px;
    border: 1px solid rgba(255, 255, 255, 0.14);
    border-radius: 10px;
    padding: 8px 10px;
    cursor: pointer;
    transition: border-color 0.12s ease, background-color 0.12s ease;
}
.oy-review-item-row.focused {
    border-color: #b491ff;
    background: rgba(180, 145, 255, 0.14);
}
.oy-review-cand-card {
    border: 1px solid rgba(255, 255, 255, 0.16);
    border-radius: 10px;
    padding: 10px 12px;
    background: rgba(255, 255, 255, 0.04);
}
@media (max-width: 767px) {
    .oy-review-panel button,
    .oy-review-panel .q-chip {
        min-height: 44px !important;
        min-width: 44px !important;
    }
}
</style>
<script>
if (!window._oyReviewKeysBound) {
    window._oyReviewKeysBound = true;
    document.addEventListener('keydown', function(e) {
        if (document.querySelector('.q-dialog__inner')) return;
        const panels = document.querySelectorAll('[data-oy-review-panel="true"]');
        let panel = null;
        for (const p of panels) {
            if (p.offsetParent !== null) {
                panel = p;
                break;
            }
        }
        if (!panel) return;

        const target = e.target;
        if (target) {
            if (target.isContentEditable) return;
            if (target.closest && target.closest('[contenteditable], [contenteditable="true"]')) return;
            if (target.matches && target.matches('input, textarea, select, option')) return;
        }
        if (e.ctrlKey || e.metaKey || e.altKey) return;

        const key = e.key;
        const allowed = ['1','2','3','4','5','Enter','s','S','Delete','z','Z','j','J','k','K','ArrowDown','ArrowUp'];
        if (!allowed.includes(key)) return;

        // Avoid hijacking Enter when focus is explicitly on a button
        if (key === 'Enter' && target && target.matches && target.matches('button, a')) return;

        e.preventDefault();
        emitEvent('oy_review_keydown', {
            panel_id: panel.getAttribute('data-panel-id') || 'uncertainty-review-panel',
            key: key,
            target_tag: target ? (target.tagName || '').toLowerCase() : '',
            is_contenteditable: !!(target && (target.isContentEditable || (target.closest && target.closest('[contenteditable]')))),
            ctrlKey: !!e.ctrlKey,
            metaKey: !!e.metaKey,
            altKey: !!e.altKey
        });
    });
}
</script>
"""


def _printing(card: Any, s: Any) -> Dict[str, Any]:
    first_img = card.card_images[0].id if len(card.card_images or []) == 1 else None
    return {
        "set_name": getattr(s, "set_name", "") or "",
        "set_code": s.set_code or "",
        "rarity": s.set_rarity or "Unknown",
        "image_id": s.image_id or first_img,
        "variant_id": s.variant_id,
    }


def _card_index(language: str = "en") -> Dict[Any, Any]:
    try:
        return ygo_service.get_card_index(language.lower()) or {}
    except Exception:
        return {}


def card_printings(card_id: Optional[int], language: str = "en") -> List[Dict[str, Any]]:
    """Every printing of a card in the local catalog (overlay variants included) (#629)."""
    card = _card_index(language).get(card_id) if card_id is not None else None
    return [_printing(card, s) for s in (card.card_sets or [])] if card else []


def _default_card_search(query: str, language: str = "en", limit: int = 20) -> List[Dict[str, Any]]:
    """Searches the local card DB: up to ``limit`` cards, each with every matching printing (#629).

    Exact name matches rank first, then names starting with the query, then the rest, so a
    card with many printings never pushes another matching card off the list.
    """
    q = (query or "").strip().lower()
    if len(q) < 2:
        return []
    found = []
    for card in _card_index(language).values():
        name = (card.name or "").lower()
        printings = [_printing(card, s) for s in (card.card_sets or [])]
        if q in name:
            hits, rank = printings, (0 if name == q else 1 if name.startswith(q) else 2)
        else:
            hits, rank = [p for p in printings if q in p["set_code"].lower()], 3
            if not hits:
                continue
        found.append((rank, name, card, hits, printings))
    found.sort(key=lambda f: (f[0], f[1]))
    matches: List[Dict[str, Any]] = []
    for _rank, _name, card, hits, printings in found[:limit]:
        first_img = card.card_images[0].id if len(card.card_images or []) == 1 else None
        for p in hits or [{"set_name": "", "set_code": "", "rarity": "Unknown", "image_id": first_img, "variant_id": None}]:
            matches.append({"card_id": card.id, "name": card.name, **p, "sets": printings})
    return matches


async def _maybe_await(result: Any) -> Any:
    if inspect.isawaitable(result):
        return await result
    return result


def _read_file_as_data_uri(path: str) -> Optional[str]:
    """Blocking disk helper intended to run only via run.io_bound()."""
    if not path or not os.path.exists(path):
        return None
    try:
        with open(path, "rb") as fh:
            b64 = base64.b64encode(fh.read()).decode("ascii")
        return f"data:image/jpeg;base64,{b64}"
    except OSError:
        return None


def _thumbnail_data_uri(item: ReviewItem, cache: Optional[Dict[str, Optional[str]]] = None) -> Optional[str]:
    """
    Returns a browser-renderable image src without blocking disk I/O.
    Local file paths are resolved asynchronously via `_load_thumbnail_async` and served from `cache`.
    """
    if item.source == "scan":
        return cache.get(item.id) if cache else None
    if item.thumbnail_bytes:
        b64 = base64.b64encode(item.thumbnail_bytes).decode("ascii")
        return f"data:image/jpeg;base64,{b64}"
    if item.thumbnail_path:
        if item.thumbnail_path.startswith(("http://", "https://", "data:")):
            return item.thumbnail_path
        if cache is not None and item.id in cache:
            return cache[item.id]
    return None


def _catalog_art(image_id, name, *, eager=False):
    """Only numeric local artwork URLs are eligible for catalog comparisons."""
    with ui.element("div").classes("oy-print-art"):
        ui.icon("image_not_supported", size="sm").classes("text-gray-500").tooltip("Artwork unavailable")
        if isinstance(image_id, int) and image_id > 0:
            image = ui.element("img").props("loading=eager" if eager else "loading=lazy")
            image.props["alt"] = f"Catalog image of {name}"
            image.props["src"] = f"/images/{image_id}.jpg"
            image.on("error", js_handler="e => { e.target.hidden = true }")


def _filter_printings(options, query):
    needle = (query or "").strip().casefold()
    for option, row in options:
        option.set_visibility(any(needle in (row.get(k) or "").casefold()
                                  for k in ("name", "set_code", "set_name", "rarity")))


def _has_variants(rows, row):
    return sum((p["card_id"], p["set_code"], p["rarity"]) ==
               (row["card_id"], row["set_code"], row["rarity"]) for p in rows) > 1


def _catalog_details(row, *, heading=None, show_print=True, variant=False):
    """Share the same visual identity between the suggestion and its alternatives."""
    if not heading:
        _catalog_art(row.get("display_image_id") or row.get("image_id"), row["name"])
    with ui.column().classes("min-w-0 flex-1 gap-1"):
        if heading:
            with ui.row().classes("items-center gap-1 text-purple-200"):
                ui.icon("check_circle" if heading in ("Best guess", "Selected", "Manual selection")
                        else "collections_bookmark", size="xs")
                ui.label(heading).classes("text-xs font-semibold uppercase tracking-wider")
        ui.label(row["name"]).classes("font-bold leading-tight " + ("text-lg" if heading else "text-sm"))
        if show_print:
            if row.get("set_name"):
                ui.label(row["set_name"]).classes("text-xs text-gray-300")
            with ui.row().classes("gap-1 items-center flex-wrap"):
                ui.label(row.get("set_code") or "No code").classes(
                    "rounded bg-black/30 px-2 py-1 font-mono text-xs")
                ui.label(row.get("rarity") or "Unknown").classes("text-sm font-semibold text-amber-200")
                if row.get("language_hint"):
                    ui.label(row["language_hint"]).classes("text-xs text-gray-300")
            if variant:
                ui.label(f"Art {row.get('image_id') or '?'} · {row.get('variant_id') or 'No variant ID'}"
                         ).classes("text-xs text-gray-400")


class _ScanChoice:
    """An explicit choice for one queue row, isolated from the editable override form."""

    def __init__(self, item):
        self.item_id = item.id
        self.item = item
        self.rows = self.available(item)
        evidence = item.raw_metadata.get("hybrid") or {}
        codes = set(evidence.get("codes") or [])
        conflicting_identity = evidence.get("conflict") or any(r.get("manual_identity") for r in self.rows)
        self.conflict = bool(conflicting_identity or len(codes) > 1)
        code = item.set_code or ""
        self.zero_ambiguity = (evidence.get("numeric_code_review") and not conflicting_identity
                               and not evidence.get("print_unresolved")
                               and re.fullmatch(r"[A-Z0-9]{2,6}-EN0[0-9]{2}", code)
                               and codes == {code, code[:-3] + "O" + code[-2:]})
        self.observed = (bool(item.set_code) and codes == {item.set_code}
                         and not self.conflict and not evidence.get("print_unresolved")
                         and not (evidence.get("localized") or {}).get("partial"))
        self.index = None
        self.language = None
        self.edition = None
        self.best = recommended_index(item, self.rows)
        if self.best is not None:
            self.choose(self.best)

    @staticmethod
    def available(item):
        return [p for p in review_options(item, ygo_service._cards_cache)
                if concrete_rarity(p["rarity"])]

    @property
    def row(self):
        return self.rows[self.index] if self.index is not None else None

    def choose(self, index):
        previous = self.row
        self.index = index if index is not None and 0 <= index < len(self.rows) else None
        # Accept confirms this visible printing including its language.
        # Never infer the physical language from the app locale.
        self.language = self.row.get("language_hint") if self.row else None
        # A foil change does not change the physical card or its edition.
        if not (previous and self.row and all(previous.get(k) == self.row.get(k)
                                             for k in ("card_id", "set_code", "image_id"))):
            self.edition = recommended_edition(self.item, self.row)

    def payload(self):
        if not self.row or not self.language or self.edition not in ("1st Edition", "Unlimited"):
            return None
        fields = ("card_id", "name", "set_code", "rarity", "image_id", "variant_id")
        return dict({key: self.row[key] for key in fields}, language=self.language,
                    edition=self.edition, first_edition=self.edition == "1st Edition")


class UncertaintyReviewPanel:
    """
    Standalone NiceGUI component for triaging uncertain Scan & Import items.

    Reusable across `src/ui/scan.py` and `src/ui/import_tools.py` (#546).
    """

    def __init__(
        self,
        queue_service: ReviewQueueService,
        *,
        on_resolve: Optional[Callable[[List[ReviewResolution]], Any]] = None,
        on_undo_resolutions: Optional[Callable[[List[ReviewResolution]], Any]] = None,
        on_queue_changed: Optional[Callable[[int], Any]] = None,
        source_filter: Optional[str] = None,
        card_search_fn: Optional[Callable[[str], List[Dict[str, Any]]]] = None,
        panel_id: str = "uncertainty-review-panel",
    ) -> None:
        self.queue_service = queue_service
        self.on_resolve = on_resolve
        self.on_undo_resolutions = on_undo_resolutions
        self.on_queue_changed = on_queue_changed
        self.default_source_filter = source_filter
        self.card_search_fn = card_search_fn or _default_card_search
        self.panel_id = panel_id

        # UI State
        self.active_filter: str = "all"
        self.search_text: str = ""
        self.focused_item_id: Optional[str] = None
        self.selected_ids: Set[str] = set()
        self.group_mode: bool = False
        self.batch_rarity_choice: str = ""
        self.batch_language_choice: str = ""
        self.last_feedback: str = ""
        self.page_size: int = 50
        self.current_page: int = 1
        self._thumb_uri_cache: Dict[str, Optional[str]] = {}
        self._thumb_loading: Set[str] = set()

        # Manual override form state for focused item
        self.manual_query: str = ""
        self.manual_results: List[Dict[str, Any]] = []
        # The body is rebuilt on every refresh (search, pick): remember whether the picker is open (#625).
        self.manual_expanded: bool = False
        self._info_item_id: Optional[str] = None
        self._reference_box = None
        self._scan_choice: Optional[_ScanChoice] = None
        self._manual_override_active = False
        self.override_card_id: Optional[int] = None
        self.override_name: str = ""
        self.override_set_code: str = ""
        self.override_rarity: str = ""
        self.override_language: str = "EN"
        self.override_first_ed: Optional[bool] = False
        self.override_condition: str = "Near Mint"
        self.override_image_id: Optional[int] = None
        self.override_variant_id: Optional[str] = None
        self.override_printings: List[Dict[str, Any]] = []  # printings of the chosen card (#629)

        self._mounted: bool = False

    # ------------------------------------------------------------------
    # Filtered Items & Focus Helpers (Pure Python — easily unit-tested)
    # ------------------------------------------------------------------

    def get_visible_items(self) -> List[ReviewItem]:
        """Returns pending items matching current chip filter and search text."""
        source = self.default_source_filter
        reason = None
        if self.active_filter == "import":
            source = "import"
        elif self.active_filter != "all":
            reason = self.active_filter
        return self.queue_service.list_items(
            status="pending",
            source=source,
            reason=reason,
            search=self.search_text,
        )

    def get_focused_item(self, visible: Optional[List[ReviewItem]] = None) -> Optional[ReviewItem]:
        items = visible if visible is not None else self.get_visible_items()
        if not items:
            self.focused_item_id = None
            return None
        for it in items:
            if it.id == self.focused_item_id:
                return it
        self.focused_item_id = items[0].id
        self._sync_override_from_item(items[0])
        return items[0]

    def _sync_override_from_item(self, item: Optional[ReviewItem]) -> None:
        if item is None:
            return
        self._scan_choice = None
        self._manual_override_active = False
        self.manual_expanded = False
        self.manual_results = []
        self.manual_query = ""
        self.override_card_id = item.card_id
        self.override_name = item.name
        self.override_set_code = item.set_code or ""
        top = item.candidates[0] if item.candidates and not has_unresolved_rarity_or_printing(item) else None
        self.override_rarity = top.rarity if top else ""
        self.override_language = item.language or "EN"
        self._confirm_printing = bool(item.raw_metadata.get("hybrid"))
        self.override_first_ed = bool(item.first_edition)
        if self._confirm_printing and not recommended_edition(
                item, {"card_id": item.card_id, "set_code": item.set_code}):
            self.override_first_ed = None
        self.override_condition = item.condition or "Near Mint"
        self.override_image_id = top.image_id if top else None
        self.override_variant_id = top.variant_id if top else None
        catalog_language = "en" if (item.raw_metadata.get("title_only") or item.raw_metadata.get("hybrid")) else (item.language or "en").lower()
        self.override_printings = card_printings(item.card_id, catalog_language)
        hybrid = item.raw_metadata.get("hybrid") or {}
        finish = hybrid.get("finish")
        if hybrid.get("localized"):
            self.override_printings = []
        if finish:
            finish = dict(finish, printings=current_printings(finish, ygo_service._cards_cache))
            # Include all exact rows even when the language catalog is no longer loaded.
            codes = {p["set_code"] for p in finish["printings"]}
            self.override_printings = list(finish["printings"]) + [
                p for p in self.override_printings if p["set_code"].strip().upper() not in codes]
            if (finish.get("catalog_prefill") and len(finish["printings"]) == 1
                    and finish["card_id"] == self.override_card_id
                    and self.override_set_code in ("", finish["set_code"])):
                row = finish["printings"][0]
                self.override_set_code = row["set_code"]
                self.override_rarity = row["rarity"]
                self.override_image_id = row["image_id"]
                self.override_variant_id = row["variant_id"]
                self.override_language = item.language if hybrid.get("localized") else "Unknown"
            self._order_printings(finish)

    def _order_printings(self, finish):
        self.override_printings.sort(key=lambda p: (
            p["set_code"] != self.override_set_code, p["rarity"] not in finish["suggested"]))

    def _choose_code(self, code, finish):
        if not code or self.override_card_id != finish["card_id"]:
            return
        if self.override_set_code != code:
            self.override_first_ed = None
        self.override_set_code = code
        self.override_image_id = self.override_variant_id = None
        self.override_rarity = ""
        self.override_language = "Unknown"
        self._order_printings(for_code(finish, self.override_card_id, code) or finish)
        self.render_body.refresh()

    def move_focus(self, delta: int) -> Optional[ReviewItem]:
        items = self.get_visible_items()
        if not items:
            self.focused_item_id = None
            return None
        cur_idx = 0
        for idx, it in enumerate(items):
            if it.id == self.focused_item_id:
                cur_idx = idx
                break
        next_idx = max(0, min(len(items) - 1, cur_idx + delta))
        target = items[next_idx]
        self.focused_item_id = target.id
        self.current_page = (next_idx // max(1, self.page_size)) + 1
        self._sync_override_from_item(target)
        return target

    def get_page_slice(self, visible_items: List[ReviewItem]) -> Tuple[List[ReviewItem], int, int]:
        """Paginates visible items (default 50/page) so 500+ queued rows stay fast."""
        total = len(visible_items)
        page_size = max(1, int(self.page_size))
        total_pages = max(1, math.ceil(total / page_size))
        self.current_page = max(1, min(self.current_page, total_pages))
        start = (self.current_page - 1) * page_size
        end = start + page_size
        return visible_items[start:end], self.current_page, total_pages

    async def _load_thumbnail_async(self, item_id: str, path: Optional[str] = None) -> None:
        if item_id in self._thumb_loading or item_id in self._thumb_uri_cache:
            return
        self._thumb_loading.add(item_id)
        try:
            item = self.queue_service.get_item(item_id)
            if not item:
                return
            if item.source == "scan":
                data = await run.io_bound(self.queue_service.read_scan_frame, item_id)
                uri = "data:image/jpeg;base64," + base64.b64encode(data).decode("ascii") if data else None
            else:
                uri = await run.io_bound(_read_file_as_data_uri, path)
            if len(self._thumb_uri_cache) >= 4:
                oldest_key = next(iter(self._thumb_uri_cache))
                self._thumb_uri_cache.pop(oldest_key, None)
            self._thumb_uri_cache[item_id] = uri
            if self._mounted and self.focused_item_id == item_id:
                self.render_body.refresh()
        finally:
            self._thumb_loading.discard(item_id)

    # ------------------------------------------------------------------
    # Actions
    # ------------------------------------------------------------------

    async def _jump_to_latest_frame(self) -> None:
        target = await run.io_bound(self.queue_service.latest_camera_frame)
        if target:
            for index, item in enumerate(self.queue_service.list_items()):
                if item.id == target:
                    self.active_filter = "all"
                    self.search_text = ""
                    self.group_mode = False
                    self.current_page = 1 + index // self.page_size
                    self.focused_item_id = target
                    self._thumb_uri_cache.pop(target, None)
                    self._sync_override_from_item(item)
                    self.refresh()
                    return
        ui.notify("No pending camera frames available.", type="info")

    async def _inspect_frame(self, source: str, label: str) -> None:
        """Show the actual JPEG pixels, with scrollable native and enlarged views."""
        with ui.dialog().props("maximized") as dialog, ui.card().classes("bg-black p-2 gap-2"):
            with ui.row().classes("items-center w-full"):
                ui.label(label).classes("text-white")
                ui.space()
                ui.button("Fit", on_click=lambda: image.style(replace=fit)).props("flat dense")
                ui.button("Actual size", on_click=lambda: image.style(replace=native)).props("flat dense")
                ui.button("2×", on_click=lambda: image.style(replace=native + "zoom:2;")).props("flat dense")
                ui.button("Close", icon="close", on_click=dialog.close).props("dense")
            with ui.element("div").classes("w-full flex-grow min-h-0 overflow-auto"):
                fit = "display:block;width:100%;height:100%;object-fit:contain;"
                native = "display:block;width:auto;height:auto;max-width:none;max-height:none;"
                image = ui.element("img").style(fit)
                image.props["src"] = source
                image.props["alt"] = label
        try:
            await dialog
        finally:
            dialog.delete()

    def _frame_button(self, source: str, label: str) -> None:
        # A native button handles pointer, Enter and Space without extra controls.
        with ui.element("button").classes("oy-review-frame").props(
            'type="button" aria-haspopup="dialog" aria-label="View full ' + label.lower() + '"'
        ).on("click", lambda: self._inspect_frame(source, label)):
            image = ui.element("img")
            image.props["src"] = source
            image.props["alt"] = label

    async def _delete_completed_frames(self) -> None:
        message = "Delete all committed, skipped and discarded scan frames? Undo cannot restore these images."
        with ui.dialog() as dialog, ui.card():
            ui.label(message)
            with ui.row():
                ui.button("Cancel", on_click=dialog.close)
                ui.button("Delete", color="negative", on_click=lambda: dialog.submit(True))
        try:
            if not await dialog:
                return
            await run.io_bound(self.queue_service.delete_completed_frames)
        except (OSError, ValueError):
            ui.notify("Some review images could not be removed.", type="warning")
        finally:
            dialog.delete()
            self._thumb_uri_cache.clear()
            self.refresh()

    async def _notify_queue_changed(self) -> None:
        if self.on_queue_changed is not None:
            await _maybe_await(self.on_queue_changed(self.queue_service.pending_count()))

    def refresh(self) -> None:
        if self._mounted:
            self.render_body.refresh()

    async def accept_candidate(self, item_id: str, candidate_index: int) -> Optional[ReviewResolution]:
        try:
            res = await run.io_bound(
                lambda: self.queue_service.resolve_item(item_id, candidate_index=candidate_index)
            )
        except Exception as exc:
            self.last_feedback = str(exc)
            ui.notify(str(exc), type="warning")
            return None

        self.selected_ids.discard(item_id)
        if self.on_resolve is not None:
            await _maybe_await(self.on_resolve([res]))
        self.last_feedback = f"Accepted {res.name} ({res.set_code or '???'} · {res.rarity})"
        await self._notify_queue_changed()
        self.refresh()
        return res

    async def apply_manual_override(self, item_id: str) -> Optional[ReviewResolution]:
        override = {
            "card_id": self.override_card_id,
            "name": self.override_name.strip() or "Unknown Card",
            "set_code": self.override_set_code.strip() or None,
            "rarity": self.override_rarity.strip() or "Unknown",
            "language": self.override_language or "EN",
            "first_edition": bool(self.override_first_ed),
            "edition": None if self.override_first_ed is None else ("1st Edition" if self.override_first_ed else "Unlimited"),
            "condition": self.override_condition or "Near Mint",
            "image_id": self.override_image_id,
            "variant_id": self.override_variant_id,
        }
        return await self._confirm_override(item_id, override)

    async def _accept_scan_choice(self, choice: _ScanChoice) -> Optional[ReviewResolution]:
        if choice is not self._scan_choice or self.focused_item_id != choice.item_id:
            return None
        override = choice.payload()
        item = self.queue_service.get_item(choice.item_id)
        if not override or not item or item.status != "pending":
            return None
        if choice.rows != choice.available(item):
            self._scan_choice = None
            self.refresh()
            ui.notify("The catalog changed. Check this printing again.", type="warning")
            return None
        return await self._confirm_override(choice.item_id, override)

    async def _confirm_override(self, item_id: str, override: Dict[str, Any]) -> Optional[ReviewResolution]:
        try:
            res = await run.io_bound(
                lambda: self.queue_service.resolve_item(item_id, manual_override=override)
            )
        except Exception as exc:
            self.last_feedback = str(exc)
            ui.notify(str(exc), type="warning")
            return None

        self.selected_ids.discard(item_id)
        if self.on_resolve is not None:
            await _maybe_await(self.on_resolve([res]))
        self.last_feedback = f"Confirmed {res.name} ({res.set_code or '???'} · {res.rarity})"
        item = self.queue_service.get_item(item_id)
        metadata = (item.raw_metadata.get("hybrid") or {}) if item else {}
        finish = for_code(metadata.get("finish"), res.card_id, res.set_code)
        if finish and finish["suggested"] and (res.card_id, res.set_code) == (finish["card_id"], finish["set_code"]):
            self.last_feedback += " · Suggested " + " / ".join(finish["suggested"])
        await self._notify_queue_changed()
        self.refresh()
        return res

    async def skip_focused(self, item_id: Optional[str] = None) -> None:
        target_id = item_id or self.focused_item_id
        if not target_id:
            return
        try:
            item = await run.io_bound(self.queue_service.skip_item, target_id)
        except Exception as exc:
            ui.notify(str(exc), type="warning")
            return
        self.selected_ids.discard(target_id)
        self.last_feedback = f"Skipped {item.name}"
        await self._notify_queue_changed()
        self.refresh()

    async def discard_focused(self, item_id: Optional[str] = None) -> None:
        target_id = item_id or self.focused_item_id
        if not target_id:
            return
        try:
            item = await run.io_bound(self.queue_service.discard_item, target_id)
        except Exception as exc:
            ui.notify(str(exc), type="warning")
            return
        self.selected_ids.discard(target_id)
        self.last_feedback = f"Discarded {item.name}"
        await self._notify_queue_changed()
        self.refresh()

    async def undo_last(self) -> None:
        entry = await run.io_bound(self.queue_service.undo_last)
        if entry is None:
            ui.notify("Nothing to undo in Review Queue.", type="info")
            return
        if entry.added_resolutions and self.on_undo_resolutions is not None:
            await _maybe_await(self.on_undo_resolutions(list(entry.added_resolutions)))
        self.last_feedback = f"Undid: {entry.description}"
        ui.notify(self.last_feedback, type="info")
        await self._notify_queue_changed()
        self.refresh()

    async def batch_resolve_items(
        self,
        item_ids: Sequence[str],
        *,
        candidate_index: Optional[int] = None,
        override: Optional[Dict[str, Any]] = None,
    ) -> List[ReviewResolution]:
        if not item_ids:
            ui.notify("Select at least one item to batch resolve.", type="info")
            return []
        try:
            resolutions = await run.io_bound(
                lambda: self.queue_service.batch_resolve(
                    item_ids,
                    candidate_index=candidate_index,
                    override=override,
                )
            )
        except Exception as exc:
            self.last_feedback = str(exc)
            ui.notify(str(exc), type="warning")
            return []

        for iid in item_ids:
            self.selected_ids.discard(iid)
        if resolutions and self.on_resolve is not None:
            await _maybe_await(self.on_resolve(resolutions))
        self.last_feedback = f"Batch resolved {len(resolutions)} items."
        ui.notify(self.last_feedback, type="positive")
        await self._notify_queue_changed()
        self.refresh()
        return resolutions

    async def batch_accept_high_confidence(self, min_confidence: float = 0.85) -> List[ReviewResolution]:
        resolutions = await run.io_bound(
            lambda: self.queue_service.batch_accept_above_threshold(
                min_confidence,
                source=self.default_source_filter,
            )
        )
        if not resolutions:
            ui.notify(
                "No eligible unambiguous items met the confidence threshold.",
                type="info",
            )
            return []
        for r in resolutions:
            self.selected_ids.discard(r.item_id)
        if self.on_resolve is not None:
            await _maybe_await(self.on_resolve(resolutions))
        self.last_feedback = f"Accepted {len(resolutions)} high-confidence items."
        ui.notify(self.last_feedback, type="positive")
        await self._notify_queue_changed()
        self.refresh()
        return resolutions

    async def batch_discard_selected(self) -> None:
        ids = list(self.selected_ids)
        if not ids:
            ui.notify("Select at least one item to discard.", type="info")
            return
        try:
            discarded = await run.io_bound(self.queue_service.batch_discard, ids)
        except Exception as exc:
            ui.notify(str(exc), type="warning")
            return
        self.selected_ids.clear()
        self.last_feedback = f"Discarded {len(discarded)} items."
        ui.notify(self.last_feedback, type="info")
        await self._notify_queue_changed()
        self.refresh()

    async def handle_keydown_event(self, payload: Dict[str, Any]) -> bool:
        """Handles `oy_review_keydown` events with strict input-focus guard."""
        if not payload:
            return False
        if payload.get("panel_id") and payload.get("panel_id") != self.panel_id:
            return False

        focused = self.get_focused_item()
        action = resolve_keyboard_action(
            str(payload.get("key") or ""),
            target_tag=payload.get("target_tag"),
            is_contenteditable=bool(payload.get("is_contenteditable", False)),
            ctrl_key=bool(payload.get("ctrlKey", False)),
            meta_key=bool(payload.get("metaKey", False)),
            alt_key=bool(payload.get("altKey", False)),
            focused_item=focused,
        )
        if action is None:
            return False

        act_name, val = action
        if act_name == "undo":
            await self.undo_last()
            return True
        if act_name == "nav_next":
            self.move_focus(1)
            self.refresh()
            return True
        if act_name == "nav_prev":
            self.move_focus(-1)
            self.refresh()
            return True
        if focused is None:
            return False
        if act_name == "pick_candidate":
            if 0 <= int(val) < len(focused.candidates):
                await self.accept_candidate(focused.id, int(val))
                return True
            return False
        if act_name == "accept_top":
            if focused.candidates and not has_unresolved_rarity_or_printing(focused):
                await self.accept_candidate(focused.id, 0)
                return True
            return False
        if act_name == "skip":
            await self.skip_focused(focused.id)
            return True
        if act_name == "discard":
            await self.discard_focused(focused.id)
            return True
        return False

    # ------------------------------------------------------------------
    # NiceGUI Rendering
    # ------------------------------------------------------------------

    def build(self) -> None:
        """Mounts the Review Queue UI inside the current NiceGUI container."""
        ui.add_head_html(REVIEW_QUEUE_CSS_JS)
        ui.on("oy_review_keydown", lambda e: self.handle_keydown_event(e.args))
        self._mounted = True
        with ui.element("div").props(
            f'data-oy-review-panel="true" data-panel-id="{self.panel_id}"'
        ).classes("w-full oy-review-panel"):
            self.render_body()

    @ui.refreshable
    def render_body(self) -> None:
        pending_total = self.queue_service.pending_count(source=self.default_source_filter)
        reason_counts = self.queue_service.counts_by_reason(source=self.default_source_filter)
        source_counts = self.queue_service.counts_by_source()
        visible_items = self.get_visible_items()
        focused_item = self.get_focused_item(visible_items)

        # Clean stale selection IDs
        visible_id_set = {it.id for it in visible_items}
        self.selected_ids &= visible_id_set

        with ui.column().classes("w-full gap-3 p-3"):
            # --- Top Bar: Title, Pending Badge, Search ---
            with ui.row().classes("w-full items-center justify-between gap-2 flex-wrap"):
                with ui.row().classes("items-center gap-2"):
                    ui.icon("fact_check", color="warning").classes("text-2xl")
                    ui.label("Uncertainty Review Queue").classes("text-lg font-bold text-white")
                    ui.badge(str(pending_total), color="warning").classes("text-xs font-bold px-2 py-1")
                    ui.label("Keys: 1–5 pick · Enter accept · S skip · Del discard · Z undo · J/K nav").classes(
                        "text-xs text-gray-400 hidden md:inline"
                    )

                ui.input(
                    placeholder="Filter by card name, set code, rarity...",
                    value=self.search_text,
                    on_change=lambda e: (setattr(self, "search_text", e.value or ""), self.render_body.refresh()),
                ).props("dense outlined clearable").classes("w-full sm:w-72")

            # --- Filter Chips ---
            with ui.row().classes("w-full items-center gap-2 flex-wrap"):
                for chip_key, chip_label in FILTER_CHIPS:
                    if chip_key == "all":
                        cnt = pending_total
                    elif chip_key == "import":
                        cnt = source_counts.get("import", 0)
                    else:
                        cnt = reason_counts.get(chip_key, 0)
                    is_active = self.active_filter == chip_key
                    ui.button(
                        f"{chip_label} ({cnt})",
                        on_click=lambda _=None, k=chip_key: (
                            setattr(self, "active_filter", k),
                            self.render_body.refresh(),
                        ),
                    ).props(
                        f'dense {"unelevated color=purple" if is_active else "outline color=grey-4"}'
                    ).classes("oy-review-touch text-xs px-3")

            # --- Batch Action Bar ---
            with ui.card().classes("w-full p-2 bg-gray-900 border border-gray-700"):
                with ui.row().classes("w-full items-center justify-between gap-2 flex-wrap"):
                    with ui.row().classes("items-center gap-2 flex-wrap"):
                        ui.button(
                            "Group Similar" if not self.group_mode else "Show List",
                            icon="workspaces",
                            on_click=lambda: (
                                setattr(self, "group_mode", not self.group_mode),
                                self.render_body.refresh(),
                            ),
                        ).props(
                            f'dense {"color=purple" if self.group_mode else "outline color=purple-3"}'
                        ).classes("oy-review-touch text-xs px-3")

                        ui.button(
                            f"Batch Resolve Selected ({len(self.selected_ids)})",
                            icon="done_all",
                            on_click=self._on_batch_resolve_selected_click,
                        ).props("dense color=positive").classes("oy-review-touch text-xs px-3")

                        ui.button(
                            "Accept High-Conf (>=85%)",
                            icon="bolt",
                            on_click=lambda: self.batch_accept_high_confidence(0.85),
                        ).props("dense outline color=info").classes("oy-review-touch text-xs px-3").tooltip(
                            "Auto-accepts >=85% matches; strictly excludes ambiguous_rarity items"
                        )

                        ui.button(
                            f"Discard Selected ({len(self.selected_ids)})",
                            icon="delete_sweep",
                            on_click=self.batch_discard_selected,
                        ).props("dense outline color=negative").classes("oy-review-touch text-xs px-3")

                    with ui.row().classes("items-center gap-2"):
                        if self.default_source_filter != "import":
                            ui.button("Latest frame", icon="photo_camera",
                                      on_click=self._jump_to_latest_frame).props("outline dense color=info")
                            ui.button("Delete completed frames", icon="delete_outline",
                                      on_click=self._delete_completed_frames).props("flat dense color=grey-4")
                        if self.last_feedback:
                            ui.label(self.last_feedback).classes("text-xs text-purple-200")
                        undo_desc = self.queue_service.last_undo_description()
                        undo_btn = ui.button(
                            "Undo Last [Z]",
                            icon="undo",
                            on_click=self.undo_last,
                        ).props("dense outline color=warning").classes("oy-review-touch text-xs px-3")
                        if undo_desc:
                            undo_btn.tooltip(f"Undo: {undo_desc}")
                        if not self.queue_service.can_undo():
                            undo_btn.disable()

            # --- Empty State ---
            if not visible_items:
                with ui.card().classes("w-full p-8 bg-gray-900 border border-gray-800 items-center text-center"):
                    ui.icon("check_circle", color="positive").classes("text-5xl mb-2")
                    ui.label("No pending uncertainties in this view.").classes("text-base font-bold text-gray-200")
                    ui.label("Keep scanning or importing — uncertain cards will park here without blocking.").classes(
                        "text-xs text-gray-400"
                    )
                return

            # --- Grouped Similar View ---
            if self.group_mode:
                self._render_groups_view()
                return

            # --- Split View: Queue List (Left) + Focused Item Inspector (Right) ---
            page_items, cur_page, total_pages = self.get_page_slice(visible_items)
            with ui.row().classes("w-full gap-4 flex-wrap lg:flex-nowrap items-start"):
                # LEFT RAIL: Pending Queue List (paginated for 500+ scale)
                with ui.card().classes("w-full lg:w-1/3 p-2 bg-gray-900 border border-gray-700"):
                    with ui.row().classes("w-full items-center justify-between mb-2 px-1"):
                        ui.label(f"Pending ({len(visible_items)})").classes("text-xs font-bold uppercase text-gray-400")
                        all_selected = len(self.selected_ids) == len(visible_items) and len(visible_items) > 0
                        ui.button(
                            "Deselect All" if all_selected else "Select All",
                            on_click=lambda: self._toggle_select_all(visible_items, not all_selected),
                        ).props("flat dense size=sm color=purple-3").classes("oy-review-touch text-xs")

                    with ui.scroll_area().classes("w-full h-[520px]"):
                        with ui.column().classes("w-full gap-2 pr-1"):
                            for item in page_items:
                                self._render_queue_row(item, is_focused=(focused_item is not None and item.id == focused_item.id))

                    if total_pages > 1:
                        with ui.row().classes("w-full items-center justify-between pt-2 border-t border-gray-800"):
                            prev_btn = ui.button(
                                "Prev",
                                icon="chevron_left",
                                on_click=lambda: (
                                    setattr(self, "current_page", max(1, self.current_page - 1)),
                                    self.render_body.refresh(),
                                ),
                            ).props("flat dense size=sm color=purple-3").classes("oy-review-touch text-xs")
                            if cur_page <= 1:
                                prev_btn.disable()
                            ui.label(f"Page {cur_page} / {total_pages}").classes("text-xs text-gray-400")
                            next_btn = ui.button(
                                "Next",
                                icon="chevron_right",
                                on_click=lambda: (
                                    setattr(self, "current_page", min(total_pages, self.current_page + 1)),
                                    self.render_body.refresh(),
                                ),
                            ).props("flat dense size=sm color=purple-3").classes("oy-review-touch text-xs")
                            if cur_page >= total_pages:
                                next_btn.disable()

                # RIGHT PANE: Focused Item Inspector
                with ui.card().classes("w-full lg:w-2/3 p-4 bg-gray-900 border border-gray-700"):
                    if focused_item is not None:
                        self._render_focused_inspector(focused_item)

    def _toggle_select_all(self, visible_items: List[ReviewItem], select: bool) -> None:
        if select:
            self.selected_ids = {it.id for it in visible_items}
        else:
            self.selected_ids.clear()
        self.render_body.refresh()

    async def _on_batch_resolve_selected_click(self) -> None:
        ids = list(self.selected_ids)
        if not ids:
            ui.notify("Select at least one item to batch resolve.", type="info")
            return

        selected_items = [self.queue_service.get_item(iid) for iid in ids]
        selected_items = [it for it in selected_items if it is not None and it.status == "pending"]
        has_ambiguous_rarity = any(it.reason == REASON_AMBIGUOUS_RARITY for it in selected_items)

        if not has_ambiguous_rarity:
            await self.batch_resolve_items(ids, candidate_index=0)
            return

        # Open a lightweight rarity picker dialog when resolving ambiguous_rarity items in batch
        rarity_options: List[str] = []
        for it in selected_items:
            for r in it.rarity_candidates:
                if r and r not in rarity_options:
                    rarity_options.append(r)
            for c in it.candidates:
                if c.rarity and c.rarity != "Unknown" and c.rarity not in rarity_options:
                    rarity_options.append(c.rarity)

        with ui.dialog() as dlg, ui.card().classes("w-96 bg-gray-900 border border-purple-500 p-4 gap-3"):
            ui.label(f"Batch Resolve {len(selected_items)} Items").classes("text-base font-bold text-white")
            ui.label(
                "Selection includes ambiguous rarity items. Choose the exact rarity to apply (never auto-guessed)."
            ).classes("text-xs text-amber-200")
            rarity_select = ui.select(
                options=rarity_options or ["Common", "Rare", "Super Rare", "Ultra Rare", "Secret Rare"],
                value=None,
                label="Explicit Rarity",
            ).props("outlined dense").classes("w-full")

            with ui.row().classes("w-full justify-end gap-2 mt-2"):
                ui.button("Cancel", on_click=dlg.close).props("flat").classes("oy-review-touch")

                async def confirm_batch():
                    chosen = rarity_select.value
                    if not chosen:
                        ui.notify("Please select a rarity.", type="warning")
                        return
                    dlg.close()
                    await self.batch_resolve_items(ids, override={"rarity": chosen})

                ui.button("Apply Rarity to Batch", on_click=confirm_batch).props("color=positive").classes(
                    "oy-review-touch"
                )
        dlg.open()

    def _render_groups_view(self) -> None:
        groups: List[ReviewGroup] = self.queue_service.group_similar_items(source=self.default_source_filter)
        with ui.column().classes("w-full gap-2"):
            for grp in groups:
                with ui.card().classes("w-full p-3 bg-gray-900 border border-gray-700"):
                    with ui.row().classes("w-full items-center justify-between gap-2 flex-wrap"):
                        with ui.column().classes("gap-0"):
                            ui.label(grp.label).classes("text-sm font-bold text-white")
                            ui.label(
                                f"{grp.count} pending items · Set: {grp.set_code or 'Mixed/Unknown'}"
                            ).classes("text-xs text-gray-400")

                        with ui.row().classes("items-center gap-2 flex-wrap"):
                            if grp.reason == REASON_AMBIGUOUS_RARITY and grp.shared_rarities:
                                for rar in grp.shared_rarities[:5]:
                                    ui.button(
                                        f"All -> {rar}",
                                        on_click=lambda _=None, ids=list(grp.item_ids), r=rar: self.batch_resolve_items(
                                            ids, override={"rarity": r}
                                        ),
                                    ).props("dense color=purple").classes("oy-review-touch text-xs px-3")
                            elif grp.reason != REASON_AMBIGUOUS_RARITY:
                                ui.button(
                                    f"Accept Top for All ({grp.count})",
                                    icon="done_all",
                                    on_click=lambda _=None, ids=list(grp.item_ids): self.batch_resolve_items(
                                        ids, candidate_index=0
                                    ),
                                ).props("dense color=positive").classes("oy-review-touch text-xs px-3")

                            ui.button(
                                "Discard Group",
                                icon="delete",
                                on_click=lambda _=None, ids=list(grp.item_ids): self._discard_group(ids),
                            ).props("dense outline color=negative").classes("oy-review-touch text-xs px-3")

    async def _discard_group(self, item_ids: List[str]) -> None:
        await run.io_bound(self.queue_service.batch_discard, item_ids)
        self.last_feedback = f"Discarded group of {len(item_ids)} items."
        await self._notify_queue_changed()
        self.refresh()

    def _render_queue_row(self, item: ReviewItem, *, is_focused: bool) -> None:
        cls = "w-full oy-review-item-row" + (" focused" if is_focused else "")
        reason_lbl = REASON_LABELS.get(item.reason, item.reason)
        conf_pct = int(round(item.overall_confidence * 100))

        def focus_this():
            self.focused_item_id = item.id
            self._sync_override_from_item(item)
            self.render_body.refresh()

        with ui.row().classes(f"{cls} items-center justify-between gap-2 no-wrap").on("click", focus_this):
            with ui.row().classes("items-center gap-2 min-w-0 flex-grow"):
                ui.checkbox(
                    value=item.id in self.selected_ids,
                    on_change=lambda e, iid=item.id: (
                        self.selected_ids.add(iid) if e.value else self.selected_ids.discard(iid),
                        self.render_body.refresh(),
                    ),
                ).props("dense").on("click.stop", lambda: None)

                with ui.column().classes("gap-0 min-w-0"):
                    ui.label(item.name).classes("text-sm font-bold text-white truncate")
                    detail = item.set_code or "No code read"
                    if item.source != "scan":
                        detail = f"{item.set_code or 'No Set'} · {item.source.upper()} · {conf_pct}%"
                    ui.label(detail).classes("text-xs text-gray-400")

            if item.source != "scan":
                ui.badge(reason_lbl, color="warning" if item.reason == REASON_AMBIGUOUS_RARITY else "purple").classes(
                    "text-[11px] shrink-0"
                )

    def _render_focused_inspector(self, item: ReviewItem) -> None:
        reason_lbl = REASON_LABELS.get(item.reason, item.reason)
        is_ambig_rarity = item.reason == REASON_AMBIGUOUS_RARITY

        evidence = item.raw_metadata.get("hybrid") or {}
        inline = item.source == "scan" and not item.candidates
        with ui.row().classes("w-full items-center justify-between gap-3 flex-wrap"):
            with ui.row().classes("items-center gap-2 flex-wrap"):
                ui.label(item.name).classes("text-lg font-bold text-white")
                if item.set_code:
                    ui.badge(item.set_code, color="grey-8").classes("text-sm font-mono")
                if not inline:
                    ui.badge(reason_lbl, color="warning" if is_ambig_rarity else "purple")
                    ui.badge(item.source.upper(), color="grey-8")

            with ui.row().classes("items-center gap-2"):
                ui.button(
                    "Skip [S]",
                    icon="skip_next",
                    on_click=lambda: self.skip_focused(item.id),
                ).props("dense outline color=grey-4").classes("oy-review-touch text-xs px-3")
                ui.button(
                    "Discard [Del]",
                    icon="delete",
                    on_click=lambda: self.discard_focused(item.id),
                ).props("dense outline color=negative").classes("oy-review-touch text-xs px-3")

        # Keep the original frame and catalog art together.
        with ui.row().classes("w-full gap-4 flex-wrap items-start"):
            # Preview Image (non-blocking: disk reads offloaded via run.io_bound)
            # Never render an old scan's catalog, warp, URL or debug path as camera evidence.
            scan = item.source == "scan"
            thumb_src = _thumbnail_data_uri(item, cache=self._thumb_uri_cache)
            loading = (not thumb_src and item.id not in self._thumb_uri_cache
                       and (scan or bool(item.thumbnail_path)))
            if loading:
                try:
                    asyncio.get_running_loop().create_task(
                        self._load_thumbnail_async(item.id, None if scan else item.thumbnail_path)
                    )
                except RuntimeError:
                    loading = False
            with ui.element("div").classes("oy-review-pair" if scan else "w-full md:w-1/3"):
                with ui.column().classes("w-full items-center gap-1 min-w-0"):
                    source_label = "Uploaded image" if item.source_detail == "upload" else "Camera frame"
                    ui.label(source_label if scan else "Import preview").classes("text-[11px] uppercase tracking-wider text-gray-400")
                    if thumb_src:
                        if scan:
                            self._frame_button(thumb_src, source_label)
                        else:
                            ui.image(thumb_src).props("fit=contain").classes("w-full h-72 object-contain rounded")
                    elif loading:
                        ui.spinner()
                    else:
                        with ui.column().classes("h-48 items-center justify-center text-gray-500"):
                            ui.icon("image_not_supported", size="lg")
                            ui.label(f"{source_label} unavailable" if scan else "No preview").classes("text-xs")

                self._reference_box = None
                if scan:
                    self._reference_box = ui.column().classes(
                        "oy-review-reference w-full items-center gap-1 min-w-0").props("aria-live=polite")
                    if not inline:
                        self._show_reference(self.override_name, self.override_image_id)

            with ui.column().classes("oy-review-actions gap-2"):
                self._finish_box = None
                self._choice_container = None
                if inline:
                    with ui.column().classes("w-full gap-2") as self._choice_container:
                        self._render_scan_choice(item)
                elif item.candidates:
                    ui.label("Catalog suggestions").classes("text-xs font-bold uppercase tracking-wider text-gray-400")
                    for idx, cand in enumerate(item.candidates[:5]):
                        self._render_candidate_card(item, cand, idx)
                else:
                    ui.label("Search for a card below.").classes("text-xs text-gray-400")

        def remember_info(event):
            if self.focused_item_id == item.id:
                self._info_item_id = item.id if event.value else None

        with ui.expansion("Info", icon="info_outline", value=self._info_item_id == item.id,
                          on_value_change=remember_info).classes("w-full bg-gray-800/40 rounded"):
            if item.source == "scan":
                confidence = f" · {item.overall_confidence:.0%}" if item.overall_confidence > 0 else ""
                ui.label(f"{reason_lbl}{confidence}").classes("text-xs text-gray-400")
            ui.label(item.reason_detail or "Verify the printing before accepting.").classes("text-sm text-gray-300")
            if evidence:
                signals = ", ".join(evidence.get("signals") or []) or "Approximate match"
                codes = ", ".join(evidence.get("codes") or []) or "No code read"
                ui.label(f"{signals} · {codes} · {evidence.get('frames', 1)} frame(s)").classes("text-xs text-gray-300")
                if evidence.get("choices"):
                    ui.label(" / ".join(evidence["choices"])).classes("text-sm text-purple-200")
                if evidence.get("model"):
                    ui.label(f"Local Qwen · {evidence['model']}").classes("text-xs text-gray-300")
                finish = evidence.get("finish") or {}
                if finish.get("signals"):
                    ui.label(" · ".join(finish["signals"])).classes("text-xs text-gray-300")
                if finish.get("reason"):
                    ui.label(finish["reason"]).classes("text-xs text-gray-400")

        # Manual Search & Override Picker
        with ui.expansion(
            "Manual Search / Override Picker",
            icon="search",
            value=self.manual_expanded,
            on_value_change=lambda e: setattr(self, "manual_expanded", bool(e.value)),
        ).classes("w-full mt-3 bg-gray-800/60 rounded border border-gray-700"):
            with ui.column().classes("w-full gap-2 p-2"):
                with ui.row().classes("w-full items-center gap-2"):
                    ui.input(
                        label="Search card name or set code",
                        value=self.manual_query,
                        on_change=lambda e: setattr(self, "manual_query", e.value or ""),
                    ).props("dense outlined").classes("flex-grow")
                    ui.button(
                        "Search",
                        icon="search",
                        on_click=self._run_manual_search,
                    ).props("dense color=purple").classes("oy-review-touch px-3")

                if self.manual_results:
                    with ui.column().classes("w-full gap-1 max-h-64 overflow-y-auto"):
                        for hit in self.manual_results:
                            with ui.element("button").props("type=button").classes(
                                    "oy-print-option oy-manual-hit").on(
                                        "click", lambda _, h=hit: self._select_manual_hit(h)):
                                _catalog_details(hit)
                                ui.icon("chevron_right", size="sm")

                if self.override_printings:
                    options = {i: self._printing_label(p) for i, p in enumerate(self.override_printings)}
                    current = next((i for i, p in enumerate(self.override_printings)
                                    if p["set_code"] == self.override_set_code and p["rarity"] == self.override_rarity
                                    and p.get("image_id") == self.override_image_id
                                    and p.get("variant_id") == self.override_variant_id), None)
                    self._printing_select = ui.select(options, label="Printing", value=current, with_input=True,
                              on_change=lambda e: self._select_printing(e.value)).props(
                        "dense outlined options-dense").classes("w-full")

                with ui.row().classes("w-full gap-2 flex-wrap"):
                    ui.input(
                        label="Card Name",
                        value=self.override_name,
                        on_change=lambda e: self._edit_override("override_name", e.value or ""),
                    ).props("dense outlined").classes("flex-grow min-w-[180px]")
                    ui.input(
                        label="Set Code",
                        value=self.override_set_code,
                        on_change=lambda e: self._edit_print_field("override_set_code", e.value or ""),
                    ).props("dense outlined").classes("w-36")
                    self._rarity_input = ui.input(
                        label="Rarity",
                        value=self.override_rarity,
                        on_change=lambda e: self._edit_print_field("override_rarity", e.value or ""),
                    ).props("dense outlined").classes("w-40")

                with ui.row().classes("w-full items-center gap-2 flex-wrap"):
                    self._review_language = ui.select(
                        (["Unknown"] if (item.raw_metadata.get("title_only") or item.raw_metadata.get("hybrid")) else []) + ["EN", "DE", "FR", "IT", "ES", "PT", "JP", "KR"],
                        label="Lang",
                        value=self.override_language,
                        on_change=lambda e: self._edit_override("override_language", e.value),
                    ).props("dense outlined").classes("w-24")
                    ui.select(
                        CARD_CONDITIONS,
                        label="Condition",
                        value=self.override_condition,
                        on_change=lambda e: self._edit_override("override_condition", e.value),
                    ).props("dense outlined").classes("w-36")
                    if item.raw_metadata.get("hybrid"):
                        self._review_edition = ui.select(
                            {False: "Unlimited", True: "1st Edition"}, label="Edition",
                            value=self.override_first_ed,
                            on_change=lambda e: self._edit_override("override_first_ed", e.value),
                        ).props("dense outlined").classes("w-40")
                    else:
                        ui.checkbox(
                            "1st Edition",
                            value=self.override_first_ed,
                            on_change=lambda e: self._edit_override("override_first_ed", bool(e.value)),
                        ).props("dense")
                    ui.space()
                    ui.button(
                        "Apply Override",
                        icon="check",
                        on_click=lambda: self.apply_manual_override(item.id),
                    ).props("dense color=positive").classes("oy-review-touch px-4 font-bold")

    def _show_reference(self, name, image_id, *, prompt=False):
        if self._reference_box is None:
            return
        self._reference_box.clear()
        with self._reference_box:
            ui.label("Catalog reference").classes("text-[11px] uppercase tracking-wider text-gray-400")
            if prompt:
                ui.label("Choose a printing to compare").classes(
                    "w-full py-12 rounded-lg bg-gray-800 text-center text-sm text-gray-400")
            else:
                _catalog_art(image_id, name, eager=True)
                ui.label("Artwork unavailable").classes("oy-no-art text-xs text-gray-400 text-center")
                ui.label("Artwork only · verify the finish").classes("oy-art-note text-xs text-gray-400 text-center")

    async def _choose_artwork(self, item, choice, row):
        card = review_artwork.source_card(ygo_service._cards_cache, row)
        if not card:
            ui.notify("Choose an exact local printing first.", type="warning")
            return

        def current():
            return (self._scan_choice is choice and self.focused_item_id == item.id
                    and choice.row is row)

        async def submit():
            if not current():
                dialog.close()
                return
            save.disable()
            try:
                art = selection["id"]
                if art not in mapped:
                    art = await review_artwork.add_reference(
                        ygo_service, row, art, upload=selection["upload"])
                if not current():
                    dialog.close()
                    return
                rows = choice.available(item)
                index = next(i for i, p in enumerate(rows)
                             if same_print(p) and p["image_id"] == art)
                choice.rows = rows
                choice.best = recommended_index(item, rows)
                choice.index = index
                dialog.close()
                self.refresh()
            except Exception:
                logger.exception("Could not select alternate artwork")
                ui.notify("Could not select artwork. Check the local catalog.", type="negative")
                save.enable()

        def same_print(other):
            return all(row[k] == other[k] for k in ("card_id", "set_code", "rarity"))

        mapped = {p["image_id"] for p in choice.rows if same_print(p) and p["image_id"]}
        selection = {}

        def preview(art, upload=None):
            selection.update(id=art, upload=upload)
            image.set_source(f"/images/{art}.jpg" if art else
                             "data:image/jpeg;base64," + base64.b64encode(upload).decode())
            image.set_visibility(True)
            save.set_text("Use for this copy" if art in mapped else "Add to local catalog and use")
            save.enable()

        async def upload_reference(event):
            try:
                data = await event.file.read()
                jpeg = await run.io_bound(review_artwork.prepare_reference, data)
                if current():
                    preview(None, jpeg)
            except Exception:
                ui.notify("Choose a valid card JPEG or PNG up to 5 MB.", type="warning")

        with ui.dialog() as dialog, ui.card().classes("w-[680px] max-w-full"):
            ui.label(card.name).classes("text-lg font-bold")
            ui.label(f'{row["set_code"]} · {row["rarity"]}').classes("font-mono")
            ui.label("Choose artwork for this copy. Adding a new option keeps all existing versions "
                     "and makes it available for future scans.").classes("text-sm")
            with ui.row().classes("w-full gap-2"):
                for art in review_artwork.artworks(card):
                    with ui.element("button").classes("w-28 border rounded p-1").on(
                            "click", lambda _, a=art: preview(a)):
                        ui.image(f"/images/{art}.jpg").props("fit=contain").classes("w-full h-36")
                        ui.label("This printing" if art in mapped else "Other artwork").classes("text-xs")
            ui.upload(label="Missing art? Upload a card reference", auto_upload=True,
                      max_file_size=review_artwork.LIMIT, on_upload=upload_reference
                      ).props('accept=".jpg,.jpeg,.png" dense').classes("w-full")
            image = ui.image().props("fit=contain").classes("w-full h-52")
            image.set_visibility(False)
            with ui.row().classes("w-full justify-end"):
                ui.button("Cancel", on_click=dialog.close).props("flat")
                save = ui.button("Use for this copy", on_click=submit)
                save.disable()
        dialog.open()

    def _render_scan_choice(self, item: ReviewItem) -> None:
        if self._manual_override_active:
            self._show_reference(self.override_name, self.override_image_id)

            def restore():
                if self.focused_item_id == item.id:
                    self._sync_override_from_item(item)
                    self.refresh()

            with ui.element("div").classes("oy-print-hero"):
                _catalog_details(dict(name=self.override_name, image_id=self.override_image_id,
                                      set_code=self.override_set_code, rarity=self.override_rarity),
                                 heading="Manual selection")
            ui.label("Use Apply Override below to save this card.").classes("text-sm text-gray-300")
            ui.button("Return to suggestions", on_click=restore).props("outline no-caps")
            return

        if not self._scan_choice or self._scan_choice.item_id != item.id:
            self._scan_choice = _ScanChoice(item)
        choice = self._scan_choice
        selected = choice.row
        if not choice.rows:
            card = _card_index().get(item.card_id)
            arts = getattr(card, "card_images", None) or []
            self._show_reference(item.name, arts[0].id if len(arts) == 1 else None)
            if card:
                with ui.element("div").classes("oy-print-hero"):
                    _catalog_details(dict(name=card.name, image_id=arts[0].id if len(arts) == 1 else None),
                                     heading="Catalog reference", show_print=False)
            ui.label("No matching printing. Use manual search below.").classes("text-sm text-gray-300")
            return

        def select(index):
            if self._scan_choice is choice:
                choice.choose(index)
                self.refresh()

        same_art = len({(p["card_id"], p.get("display_image_id") or p["image_id"])
                        for p in choice.rows}) == 1
        rarity_only = (same_art and len({p["set_code"] for p in choice.rows}) == 1
                       and len({p["rarity"] for p in choice.rows}) == len(choice.rows))
        reference = selected or (choice.rows[0] if same_art else {})
        self._show_reference(reference.get("name"), reference.get("display_image_id") or reference.get("image_id"),
                             prompt=not reference)
        if selected or same_art:
            with ui.element("div").classes("oy-print-hero"):
                if selected:
                    heading = "Best guess" if choice.index == choice.best else "Selected"
                    _catalog_details(selected, heading=heading, variant=_has_variants(choice.rows, selected))
                else:
                    preview = dict(choice.rows[0], rarity="Choose rarity")
                    _catalog_details(preview, heading="Catalog match", show_print=rarity_only)
        if selected and review_artwork.source_card(ygo_service._cards_cache, selected):
            ui.button("Choose or report artwork", icon="collections",
                      on_click=lambda: self._choose_artwork(item, choice, selected)).props("flat dense")
        if choice.conflict or (selected and not choice.observed):
            note = "Conflicting reads. " if choice.conflict else ""
            if choice.zero_ambiguity:
                note = f"Check the set code {item.set_code}. The scanner read both 0 and O. "
            note += ("Accept confirms this printing and language." if selected
                     else "Check the card and printing.")
            ui.label(note).classes("text-sm text-amber-300")

        others = [(i, p) for i, p in enumerate(choice.rows) if i != choice.index]
        if others and rarity_only:
            with ui.row().classes("w-full items-center gap-2"):
                if selected:
                    ui.label("Other rarities").classes("text-xs text-gray-300")
                for i, row in others:
                    ui.button(row["rarity"], on_click=lambda _, index=i: select(index)).props(
                        "outline no-caps color=purple-2").classes("oy-review-touch")
        elif others:
            if selected and len(others) > 2:
                section = ui.expansion(f"Other printings ({len(others)})", icon="compare_arrows").props(
                    "dense").classes("w-full rounded bg-gray-800/60")
            else:
                ui.label("Other printings" if selected else "Choose a printing").classes("text-sm font-semibold")
                section = ui.column().classes("w-full gap-1")
            with section:
                with ui.column().classes("w-full gap-1 max-h-64 overflow-y-auto"):
                    options = []
                    if len(others) > 5:
                        ui.input("Filter printings").props("outlined dense clearable").classes(
                            "sticky top-0 w-full bg-gray-900 z-10").on_value_change(
                                lambda e: _filter_printings(options, e.value))
                    for i, row in others:
                        with ui.element("button").props("type=button").classes("oy-print-option").on(
                                "click", lambda _, index=i: select(index)) as option:
                            _catalog_details(row, variant=_has_variants(choice.rows, row))
                            ui.icon("chevron_right", size="sm")
                            options.append((option, row))

        if selected and selected.get("provenance") == "reference":
            ui.label("Comparison rarity. Confirm it on the card.").classes("text-sm text-amber-300")
        evidence = item.raw_metadata.get("hybrid") or {}
        code = selected["set_code"] if selected else item.set_code
        finish = for_code(evidence.get("finish"), item.card_id, code)
        if finish and finish.get("suggested") and (not selected or selected["card_id"] == item.card_id):
            ui.label("Check first · " + " / ".join(finish["suggested"])).classes("text-sm text-purple-200")

        def update(field, value):
            if choice is self._scan_choice:
                setattr(choice, field, value)
                accept.set_enabled(choice.payload() is not None)

        if selected:
            if not selected.get("language_hint"):
                ui.select(["EN", "DE", "FR", "IT", "ES", "PT", "JP", "KR"], label="Language",
                          value=choice.language, on_change=lambda e: update("language", e.value)
                          ).props("outlined dense").classes("w-full")
            ui.radio(["1st Edition", "Unlimited"], value=choice.edition,
                     on_change=lambda e: update("edition", e.value)).props("inline dense").classes("gap-4 py-2")

        if "copy" in item.reason_detail.lower() or "Repeated identity" in evidence.get("signals", ()):
            ui.label("Possible duplicate. Only accept another physical copy.").classes("text-sm text-amber-300")
        accept = ui.button("Accept", icon="check", on_click=lambda: self._accept_scan_choice(choice)
                           ).props("color=positive").classes("oy-review-touch font-bold")
        accept.set_enabled(choice.payload() is not None)

    def _render_candidate_card(self, item: ReviewItem, cand: ReviewCandidate, idx: int) -> None:
        conf_pct = int(round(cand.confidence * 100))
        with ui.row().classes("w-full oy-review-cand-card items-center justify-between gap-2 flex-wrap"):
            _catalog_art(cand.image_id, cand.name)
            with ui.column().classes("gap-0 min-w-0 flex-grow"):
                with ui.row().classes("items-center gap-2 flex-wrap"):
                    ui.badge(str(idx + 1), color="purple").classes("text-xs font-bold")
                    ui.label(cand.name).classes("text-sm font-bold text-white")
                    ui.badge(cand.set_code or "Unknown Set", color="grey-8").classes("text-xs font-mono")
                    ui.badge(cand.rarity, color="amber-9").classes("text-xs")
                meta = f"{cand.edition} · {cand.language} · {conf_pct}% confidence"
                if cand.reason_note:
                    meta += f" · {cand.reason_note}"
                ui.label(meta).classes("text-xs text-gray-400")

            ui.button(
                f"Accept [{idx + 1}]",
                icon="check",
                on_click=lambda _=None, iid=item.id, cidx=idx: self.accept_candidate(iid, cidx),
            ).props("dense color=positive").classes("oy-review-touch px-3 font-bold")

    async def _run_manual_search(self) -> None:
        self.manual_expanded = True  # searching happens inside the picker: keep it open
        query = self.manual_query.strip()
        if not query:
            self.manual_results = []
            self.render_body.refresh()
            return
        self.manual_results = await run.io_bound(self.card_search_fn, query)
        self.render_body.refresh()

    def _printing_label(self, p):
        label = f"{p['set_code'] or 'No Set'} · {p['rarity']}"
        if p.get("set_name"):
            label += " · " + p["set_name"]
        if sum(q["set_code"] == p["set_code"] and q["rarity"] == p["rarity"]
               for q in self.override_printings) > 1:
            label += f" · art {p.get('image_id') or '?'} · {p.get('variant_id') or 'no variant ID'}"
        return label

    def _select_manual_hit(self, hit: Dict[str, Any]) -> None:
        self.manual_expanded = True
        self._scan_choice = None
        self._manual_override_active = True
        if getattr(self, "_confirm_printing", False):
            self.override_language = "Unknown"
            if self.override_card_id != hit.get("card_id") or self.override_set_code != hit.get("set_code"):
                self.override_first_ed = None
        self.override_card_id = hit.get("card_id")
        self.override_name = str(hit.get("name") or "")
        self.override_set_code = str(hit.get("set_code") or "")
        self.override_rarity = hit["rarity"] if concrete_rarity(hit.get("rarity")) else ""
        self.override_image_id = hit.get("image_id")
        self.override_variant_id = hit.get("variant_id")
        self.override_printings = list(hit.get("sets") or [])
        self.render_body.refresh()

    def _edit_override(self, field: str, value: Any) -> None:
        if getattr(self, field) == value:
            return
        setattr(self, field, value)
        # Editing the manual form invalidates even a previously enabled
        # suggestion. Refresh the summary only, keeping input focus intact.
        box = getattr(self, "_choice_container", None)
        if box is not None:
            self._scan_choice = None
            self._manual_override_active = True
            box.clear()
            with box:
                self._render_scan_choice(self.get_focused_item())
        elif getattr(self, "_reference_box", None) is not None:
            self._show_reference(self.override_name, self.override_image_id)

    def _edit_print_field(self, field: str, value: str) -> None:
        if getattr(self, field) != value:
            self.override_variant_id = None
            self.override_image_id = None
            if getattr(self, "_printing_select", None):
                self._printing_select.set_value(None)
            if field == "override_set_code":
                if getattr(self, "_confirm_printing", False):
                    self.override_language = "Unknown"
                    self.override_first_ed = None
                    if getattr(self, "_review_language", None) is not None:
                        self._review_language.set_value("Unknown")
                    if getattr(self, "_review_edition", None) is not None:
                        self._review_edition.set_value(None)
                self.override_rarity = ""
                if getattr(self, "_rarity_input", None):
                    self._rarity_input.set_value("")
                if getattr(self, "_finish_box", None):
                    self._finish_box.set_visibility(False)
            self._edit_override(field, value)

    def _select_printing(self, index: Optional[int]) -> None:
        """Fills set code, rarity and image from one printing of the chosen card (#629)."""
        if index is None or not (0 <= index < len(self.override_printings)):
            return
        p = self.override_printings[index]
        self._scan_choice = None
        self._manual_override_active = True
        if getattr(self, "_confirm_printing", False) and self.override_set_code != p["set_code"]:
            self.override_language = "Unknown"
            self.override_first_ed = None
        self.override_set_code = p["set_code"]
        self.override_rarity = p["rarity"] if concrete_rarity(p["rarity"]) else ""
        self.override_image_id = p.get("image_id")
        self.override_variant_id = p.get("variant_id")
        self.manual_expanded = True
        self.render_body.refresh()
