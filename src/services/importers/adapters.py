from __future__ import annotations

from abc import ABC, abstractmethod
import csv
import io
import json
import re
from typing import Any, Dict, List, Optional, Tuple

from src.core.models import StorageDefinition
from src.services.cardmarket_parser import CardmarketParser
from src.services.importers.models import (
    AdapterParseResult,
    FailedImportRow,
    ImportRecord,
    normalize_condition,
    normalize_language,
    normalize_rarity,
    parse_bool,
    parse_price,
)
from src.services.importers.traits import FIRST, LIMITED, editions_in, read_traits


def _decode_bytes(content: bytes) -> str:
    try:
        return content.decode("utf-8-sig")
    except UnicodeDecodeError:
        return content.decode("latin-1")


def _safe_int(value: Any) -> Optional[int]:
    if value is None or value == "":
        return None
    if isinstance(value, bool):
        return None
    if isinstance(value, int):
        return value
    text = str(value).strip()
    if not text:
        return None
    try:
        return int(text)
    except ValueError:
        return None


def _parse_storage_definitions(raw_defs: Any, failed_rows: List[FailedImportRow]) -> List[StorageDefinition]:
    defs: List[StorageDefinition] = []
    if not isinstance(raw_defs, list):
        return defs
    for idx, item in enumerate(raw_defs):
        if isinstance(item, StorageDefinition):
            defs.append(item)
        elif isinstance(item, dict) and item.get("name"):
            try:
                defs.append(StorageDefinition(**item))
            except Exception as exc:
                failed_rows.append(
                    FailedImportRow(
                        reason=f"Invalid storage definition: {exc}",
                        source_line=json.dumps(item, ensure_ascii=False),
                        row_index=idx,
                        raw_data=item,
                    )
                )
    return defs


# "Export as JSON/CSV" of the Cards page: ``price_today`` (before: ``price``) is what the printing was worth then, not what anybody paid.
SHOWN_PRICE_NOT_IMPORTED = ("A price in this list was not taken as paid: in a list that OpenYuGi exported it is what a card was "
                            "worth.")
# The same for a table, where the column can be chosen. Today's lists call it "price_today", which is never read as paid.
OLDER_PRICE_NOT_IMPORTED = ("This looks like a list that OpenYuGi exported before, so its column price was not taken as paid. "
                            "If you paid it, choose it as Price paid under Columns.")
OLDER_COLUMNS = frozenset(("name", "card_id", "set_code", "rarity", "language", "condition", "first_edition", "quantity", "storage",
                           "position", "price", "currency"))


# One column or field says one field of a storage. Each line of a storage says it again.
STORAGE_COLUMNS = {"storage_type": "type", "storage_layout": "layout_type", "storage_pages": "pages", "storage_rows": "rows",
                   "storage_columns": "cols", "storage_dividers": "dividers", "storage_description": "description",
                   "storage_set_code": "set_code", "storage_image": "image_path"}
SHOWN_COLUMNS = ("name", "card_id", "set_code", "rarity", "language", "condition", "first_edition", "quantity", "storage", "position", "price_today",
                 "currency", "purchase_price", "priced_quantity", "purchase_date", "market_value", "scanned_at", "variant_id", "image_id",
                 *STORAGE_COLUMNS)
def storages_of_lines(lines: List[Dict[str, Any]]) -> Tuple[List[StorageDefinition], List[FailedImportRow]]:
    """The storages that lines of an exported list describe; a storage without any word about it is left to be made as usual."""
    found: Dict[str, Dict[str, Any]] = {}
    for line in lines:
        name = str(line.get("storage") or "").strip()
        said = {field: line.get(column) for column, field in STORAGE_COLUMNS.items() if line.get(column) not in (None, "", [])}
        if name and said and name not in found:
            if isinstance(said.get("dividers"), str):
                try:
                    said["dividers"] = json.loads(said["dividers"])
                except ValueError:
                    pass  # said as it is below
            found[name] = {"name": name, **said}
    failed: List[FailedImportRow] = []
    return _parse_storage_definitions(list(found.values()), failed), failed


def _is_session(payload: Any) -> bool:
    """What ``GET /scan/session/export`` writes."""
    return isinstance(payload, dict) and isinstance(payload.get("items"), list) and "exported_at" in payload


def _collection_of(payload: Any) -> Any:
    """The collection in ``payload``: the export route puts it under ``collection``."""
    if isinstance(payload, dict) and "cards" not in payload and isinstance(payload.get("collection"), dict):
        return payload["collection"]
    return payload


def _parse_nested_collection_dict(
    data: Dict[str, Any],
    source_format: str,
    allow_unlisted_variant: bool = True,
) -> AdapterParseResult:
    records: List[ImportRecord] = []
    failed_rows: List[FailedImportRow] = []
    storage_defs = _parse_storage_definitions(data.get("storage_definitions", []), failed_rows)

    cards_list = data.get("cards")
    if not isinstance(cards_list, list):
        failed_rows.append(
            FailedImportRow(
                reason="Invalid collection payload: missing 'cards' list",
                source_line=str(list(data.keys())),
            )
        )
        return AdapterParseResult(
            records=records,
            failed_rows=failed_rows,
            storage_definitions=storage_defs,
            source_format=source_format,
        )

    row_idx = 0
    for card_data in cards_list:
        if not isinstance(card_data, dict):
            failed_rows.append(
                FailedImportRow(
                    reason="Malformed card entry (expected object)",
                    source_line=str(card_data),
                    row_index=row_idx,
                )
            )
            row_idx += 1
            continue

        card_id = _safe_int(card_data.get("card_id"))
        card_name = card_data.get("name")
        if card_id is None and not card_name:
            failed_rows.append(
                FailedImportRow(
                    reason="Card object missing both 'card_id' and 'name'",
                    source_line=json.dumps(card_data, ensure_ascii=False),
                    row_index=row_idx,
                    raw_data=card_data,
                )
            )
            row_idx += 1
            continue

        variants = card_data.get("variants", [])
        if not isinstance(variants, list):
            failed_rows.append(
                FailedImportRow(
                    reason="Card object has invalid 'variants' list",
                    source_line=json.dumps(card_data, ensure_ascii=False),
                    row_index=row_idx,
                    raw_data=card_data,
                )
            )
            row_idx += 1
            continue

        for variant_data in variants:
            if not isinstance(variant_data, dict):
                failed_rows.append(
                    FailedImportRow(
                        reason="Malformed variant object",
                        source_line=str(variant_data),
                        row_index=row_idx,
                    )
                )
                row_idx += 1
                continue

            set_code = (variant_data.get("set_code") or "").strip()
            rarity = (variant_data.get("rarity") or "").strip()
            image_id = _safe_int(variant_data.get("image_id"))
            variant_id = variant_data.get("variant_id") or None

            if not set_code or not rarity:
                failed_rows.append(
                    FailedImportRow(
                        reason="Variant missing required 'set_code' or 'rarity'",
                        source_line=json.dumps(variant_data, ensure_ascii=False),
                        row_index=row_idx,
                        raw_data=variant_data,
                    )
                )
                row_idx += 1
                continue

            entries = variant_data.get("entries", [])
            if not isinstance(entries, list):
                failed_rows.append(
                    FailedImportRow(
                        reason="Variant has invalid 'entries' list",
                        source_line=json.dumps(variant_data, ensure_ascii=False),
                        row_index=row_idx,
                        raw_data=variant_data,
                    )
                )
                row_idx += 1
                continue

            for entry_data in entries:
                if not isinstance(entry_data, dict):
                    failed_rows.append(
                        FailedImportRow(
                            reason="Malformed entry object",
                            source_line=str(entry_data),
                            row_index=row_idx,
                        )
                    )
                    row_idx += 1
                    continue

                qty = _safe_int(entry_data.get("quantity"))
                if qty is None or qty <= 0:
                    failed_rows.append(
                        FailedImportRow(
                            reason=f"Invalid entry quantity: {entry_data.get('quantity')}",
                            source_line=json.dumps(entry_data, ensure_ascii=False),
                            row_index=row_idx,
                            raw_data=entry_data,
                        )
                    )
                    row_idx += 1
                    continue

                storage_loc = entry_data.get("storage_location")
                if isinstance(storage_loc, str):
                    storage_loc = storage_loc.strip() or None

                records.append(
                    ImportRecord(
                        source_line=json.dumps(
                            {
                                "card_id": card_id,
                                "set_code": set_code,
                                "rarity": rarity,
                                "entry": entry_data,
                            },
                            ensure_ascii=False,
                        ),
                        row_index=row_idx,
                        card_id=card_id,
                        name=card_name,
                        set_code=set_code,
                        rarity=rarity,
                        image_id=image_id,
                        variant_id=variant_id,
                        quantity=qty,
                        condition=normalize_condition(entry_data.get("condition")),
                        language=normalize_language(entry_data.get("language")),
                        first_edition=parse_bool(entry_data.get("first_edition"), default=False),
                        storage_location=storage_loc,
                        purchase_price=parse_price(entry_data.get("purchase_price")),
                        priced_quantity=_safe_int(entry_data.get("priced_quantity")),
                        market_value=parse_price(entry_data.get("market_value")),
                        purchase_date=entry_data.get("purchase_date") or None,
                        allow_unlisted_variant=allow_unlisted_variant,
                        raw_data=entry_data,
                    )
                )
                row_idx += 1

    return AdapterParseResult(
        records=records,
        failed_rows=failed_rows,
        storage_definitions=storage_defs,
        source_format=source_format,
    )


class ImportAdapter(ABC):
    """Abstract base class for pluggable import format adapters."""

    format_name: str = "generic"

    @abstractmethod
    def can_handle(self, content: bytes, filename: str = "") -> bool:
        """Return True if this adapter can parse the given content/filename."""

    @abstractmethod
    def parse(self, content: bytes, filename: str = "", **kwargs: Any) -> AdapterParseResult:
        """Parse raw bytes into canonical ImportRecords + FailedImportRows."""


class JsonBackupAdapter(ImportAdapter):
    """
    Parses OpenYuGi JSON and YAML collection backups.
    Preserves ALL entry metadata (storage_location, purchase_price, market_value,
    purchase_date, image_id) and storage_definitions.
    """

    format_name = "json_backup"

    def can_handle(self, content: bytes, filename: str = "") -> bool:
        lower = filename.lower()
        if lower.endswith((".yaml", ".yml")):
            return True
        if lower.endswith(".json"):
            try:
                parsed = _collection_of(json.loads(_decode_bytes(content)))
                return isinstance(parsed, dict) and "cards" in parsed
            except Exception:
                return False
        return False

    def parse(self, content: bytes, filename: str = "", **kwargs: Any) -> AdapterParseResult:
        text = _decode_bytes(content)
        lower = filename.lower()
        data: Any = None

        if lower.endswith((".yaml", ".yml")):
            try:
                import yaml
            except ImportError:
                return AdapterParseResult(
                    failed_rows=[
                        FailedImportRow(
                            reason="PyYAML is required to import YAML backup files",
                            source_line=filename or "<yaml>",
                        )
                    ],
                    source_format=self.format_name,
                )
            try:
                data = yaml.safe_load(text)
            except Exception as exc:
                return AdapterParseResult(
                    failed_rows=[
                        FailedImportRow(
                            reason=f"Invalid YAML syntax: {exc}",
                            source_line=filename or "<yaml>",
                        )
                    ],
                    source_format=self.format_name,
                )
        else:
            try:
                data = json.loads(text)
            except Exception as exc:
                return AdapterParseResult(
                    failed_rows=[
                        FailedImportRow(
                            reason=f"Invalid JSON syntax: {exc}",
                            source_line=filename or "<json>",
                        )
                    ],
                    source_format=self.format_name,
                )

        data = _collection_of(data)
        if not isinstance(data, dict):
            return AdapterParseResult(
                failed_rows=[
                    FailedImportRow(
                        reason="Backup payload must be a JSON/YAML object containing 'cards'",
                        source_line=filename or "<backup>",
                    )
                ],
                source_format=self.format_name,
            )

        return _parse_nested_collection_dict(data, source_format=self.format_name, allow_unlisted_variant=True)


class ScanExportAdapter(ImportAdapter):
    """
    Parses OpenYuGi scan JSON exports (both legacy flat list format and nested collection format).
    Preserves storage_location + all metadata without hard-aborting on missing storages.
    """

    format_name = "scan_export"

    def can_handle(self, content: bytes, filename: str = "") -> bool:
        lower = filename.lower()
        if not lower.endswith(".json") and lower != "":
            return False
        try:
            parsed = json.loads(_decode_bytes(content))
        except Exception:
            return False
        if isinstance(parsed, list) or _is_session(parsed):
            return True
        if isinstance(parsed, dict) and "cards" in parsed and "scan" in lower:
            return True
        return False

    def parse(self, content: bytes, filename: str = "", **kwargs: Any) -> AdapterParseResult:
        text = _decode_bytes(content)
        try:
            data = json.loads(text)
        except Exception as exc:
            return AdapterParseResult(
                failed_rows=[
                    FailedImportRow(
                        reason=f"Invalid Scan Export JSON: {exc}",
                        source_line=filename or "<scan_export>",
                    )
                ],
                source_format=self.format_name,
            )

        session = _is_session(data)
        if session:
            data = data["items"]
        if isinstance(data, dict):
            return _parse_nested_collection_dict(data, source_format=self.format_name, allow_unlisted_variant=True)

        if not isinstance(data, list):
            return AdapterParseResult(
                failed_rows=[
                    FailedImportRow(
                        reason="Scan export must be a JSON list or nested collection object",
                        source_line=filename or "<scan_export>",
                    )
                ],
                source_format=self.format_name,
            )

        records: List[ImportRecord] = []
        failed_rows: List[FailedImportRow] = []

        for idx, item in enumerate(data):
            if not isinstance(item, dict):
                failed_rows.append(
                    FailedImportRow(
                        reason="Malformed scan item (expected object)",
                        source_line=str(item),
                        row_index=idx,
                    )
                )
                continue

            if session and (item.get("open") or item.get("state") != "ready"):
                unsure = ", ".join(str(part) for part in item.get("open") or ()) or "the card"
                failed_rows.append(
                    FailedImportRow(
                        reason=f"{item.get('name') or 'A card'} still had an open question in the scan list ({unsure}); it is not imported.",
                        source_line=json.dumps(item, ensure_ascii=False),
                        row_index=idx,
                        raw_data=item,
                    )
                )
                continue

            card_id = _safe_int(item.get("card_id"))
            name = item.get("name")
            set_code = (item.get("set_code") or "").strip()
            rarity = (item.get("rarity") or "").strip()
            qty = _safe_int(item.get("quantity", 1))

            if card_id is None and not name and not set_code:
                failed_rows.append(
                    FailedImportRow(
                        reason="Scan item missing card_id, name, and set_code",
                        source_line=json.dumps(item, ensure_ascii=False),
                        row_index=idx,
                        raw_data=item,
                    )
                )
                continue

            if qty is None or qty <= 0:
                failed_rows.append(
                    FailedImportRow(
                        reason=f"Invalid scan item quantity: {item.get('quantity')}",
                        source_line=json.dumps(item, ensure_ascii=False),
                        row_index=idx,
                        raw_data=item,
                    )
                )
                continue

            # The list of the Cards page says storage and position.
            storage_loc = item.get("storage_location") or item.get("storage")
            if isinstance(storage_loc, str):
                storage_loc = storage_loc.strip() or None
            position = item.get("storage_position") or item.get("position")

            records.append(
                ImportRecord(
                    source_line=json.dumps(item, ensure_ascii=False),
                    row_index=idx,
                    card_id=card_id,
                    name=name,
                    set_code=set_code or None,
                    rarity=rarity or None,
                    image_id=_safe_int(item.get("image_id")),
                    variant_id=item.get("variant_id") or None,
                    quantity=qty,
                    condition=normalize_condition(item.get("condition")),
                    language=normalize_language(item.get("language")),
                    first_edition=parse_bool(item.get("first_edition"), default=False),
                    storage_location=storage_loc,
                    purchase_price=parse_price(item.get("purchase_price")),
                    priced_quantity=_safe_int(item.get("priced_quantity")),
                    market_value=parse_price(item.get("market_value")),
                    purchase_date=item.get("purchase_date") or None,
                    allow_unlisted_variant=True,
                    raw_data={**item, "storage_position": position},
                )
            )

        shown = any(isinstance(item, dict) and item.get("price") is not None for item in data)
        storages, broken = storages_of_lines([item for item in data if isinstance(item, dict)])
        return AdapterParseResult(
            records=records,
            failed_rows=failed_rows + broken,
            storage_definitions=storages,
            source_format=self.format_name,
            warnings=[SHOWN_PRICE_NOT_IMPORTED] if shown else [],
        )


class CardmarketAdapter(ImportAdapter):
    """
    Hardened Cardmarket adapter supporting:
      1. Order PDF / text exports ('Yugioh Singles:' section) with purchase_price capture & zero silent drops
      2. Cardmarket CSV exports
      3. Cardmarket wants list text
    """

    format_name = "cardmarket"

    # Wants list patterns: e.g. "3x Blue-Eyes White Dragon (LOB) [NM]" or "2 Dark Magician (SDY) [1st Edition] [DE]"
    WANTS_LINE_REGEX = re.compile(
        r"^(?P<qty>\d+)\s*x?\s+(?P<name>[^(\[\n]+?)"
        r"(?P<rest>(?:\s*(?:\([^()]*\)|\[[^\[\]]*\]))*)"
        r"\s*$"
    )
    BRACKETS = re.compile(r"\(([^()]*)\)|\[([^\[\]]*)\]")

    def can_handle(self, content: bytes, filename: str = "") -> bool:
        lower = filename.lower()
        if lower.endswith(".pdf"):
            return True
        if lower.endswith(".txt"):
            text = _decode_bytes(content)
            return "Yugioh Singles:" in text or "cardmarket" in lower
        return False

    def _parse_cardmarket_csv(self, text: str) -> AdapterParseResult:
        csv_adapter = CsvColumnMapperAdapter()
        result = csv_adapter.parse(
            text.encode("utf-8"),
            filename="cardmarket.csv",
            preset="cardmarket",
        )
        result.source_format = self.format_name
        return result

    def _parse_wants_list(self, text: str) -> AdapterParseResult:
        records: List[ImportRecord] = []
        failed_rows: List[FailedImportRow] = []

        for idx, raw_line in enumerate(text.splitlines()):
            line = raw_line.strip()
            if not line or line.startswith("#") or line.startswith("//"):
                continue

            match = self.WANTS_LINE_REGEX.match(line)
            set_hints: List[str] = []
            traits: List[str] = []
            square: List[str] = []
            codes: List[str] = []
            for found in self.BRACKETS.finditer(match.group("rest") if match else ""):
                round_, content = found.group(1), (found.group(1) or found.group(2) or "").strip()
                if not content or re.fullmatch(r"n\s*/\s*a|n\.a\.?|-+", content, re.IGNORECASE):
                    continue
                if round_ is None:
                    square.append(content)
                    continue
                said = read_traits([content])
                # Round brackets hold the set. "(DE)" or "(SE)" can be one, so only words that are no code count as traits.
                wordy = not all(re.fullmatch(r"[A-Za-z]{2,3}", part.strip()) for part in re.split(r"[,;|/]", content))
                (traits if wordy and not said.unknown else set_hints).append(content)
                if not wordy and not said.unknown:
                    codes.append(content)  # a set, unless no set has it: only the catalog can tell
            if not match or len(set_hints) > 1:
                failed_rows.append(
                    FailedImportRow(
                        reason="Unrecognized Cardmarket wants list line",
                        source_line=line,
                        row_index=idx,
                    )
                )
                continue

            qty = int(match.group("qty"))
            name = match.group("name").strip()
            set_hint = set_hints[0] if set_hints else ""
            # A square bracket that says nothing known is kept: it may name a set, which only the catalog can tell.
            unknown = [content for content in square if not any(vars(read_traits([content]))[what] for what in ("condition", "edition", "language", "rarity"))
                       and not read_traits([content]).twice]
            said = read_traits(traits + [content for content in square if content not in unknown])

            set_code = set_hint if "-" in set_hint else None
            set_prefix = set_hint if (set_hint and "-" not in set_hint) else None
            notes = list(said.twice)
            notes += [f"{part[:40]!r} in brackets is not known; nothing is taken from it." for part in said.unknown]

            records.append(
                ImportRecord(
                    source_line=line,
                    row_index=idx,
                    name=name,
                    set_code=set_code,
                    set_prefix=set_prefix,
                    rarity=said.rarity,
                    quantity=qty,
                    condition=said.condition or "Near Mint",
                    language=said.language or "EN",
                    language_said=said.language is not None,
                    first_edition=said.edition == FIRST,
                    edition_said=said.edition,
                    brackets_unknown=unknown,
                    brackets_codes=codes[0] if codes and codes[0] == set_hint else None,
                    notes=notes,
                    raw_data={key: value for key, value in (("condition", said.condition), ("language", said.language)) if value},
                )
            )

        return AdapterParseResult(
            records=records,
            failed_rows=failed_rows,
            source_format=self.format_name,
        )

    def parse(self, content: bytes, filename: str = "", **kwargs: Any) -> AdapterParseResult:
        lower = filename.lower()

        # 1. PDF order document
        if lower.endswith(".pdf"):
            try:
                parsed_rows, failed_parsed = CardmarketParser.parse_file_with_failures(content, filename)
            except Exception as exc:
                return AdapterParseResult(
                    failed_rows=[
                        FailedImportRow(
                            reason=f"Failed to parse Cardmarket PDF: {exc}",
                            source_line=filename,
                        )
                    ],
                    source_format=self.format_name,
                )
            return self._convert_order_rows(parsed_rows, failed_parsed)

        text = _decode_bytes(content)

        # 2. Cardmarket CSV export
        if lower.endswith(".csv"):
            return self._parse_cardmarket_csv(text)

        # 3. Cardmarket order text ('Yugioh Singles:' section)
        if "Yugioh Singles:" in text:
            parsed_rows, failed_parsed = CardmarketParser.parse_text_with_failures(text)
            return self._convert_order_rows(parsed_rows, failed_parsed)

        # 4. Cardmarket wants list text
        return self._parse_wants_list(text)

    def _convert_order_rows(self, parsed_rows: List[Any], failed_parsed: List[Any]) -> AdapterParseResult:
        records: List[ImportRecord] = []
        failed_rows: List[FailedImportRow] = []

        for idx, row in enumerate(parsed_rows):
            records.append(
                ImportRecord(
                    source_line=row.original_line,
                    row_index=idx,
                    name=row.name,
                    set_prefix=row.set_prefix,
                    card_number=row.number,
                    rarity=row.set_rarity or normalize_rarity(row.rarity_abbr),
                    quantity=row.quantity,
                    condition=row.set_condition or normalize_condition(row.condition),
                    language=normalize_language(row.language),
                    first_edition=row.first_edition,
                    purchase_price=row.purchase_price,
                    comment=row.comment,
                )
            )

        for idx, frow in enumerate(failed_parsed):
            failed_rows.append(
                FailedImportRow(
                    reason=frow.failure_reason or "Failed to parse Cardmarket line",
                    source_line=frow.original_line,
                    row_index=idx,
                )
            )

        return AdapterParseResult(
            records=records,
            failed_rows=failed_rows,
            source_format=self.format_name,
        )


# Canonical field aliases per CSV preset (lowercase header keys)
CSV_PRESETS: Dict[str, Dict[str, List[str]]] = {
    "tcgplayer": {
        "quantity": ["quantity", "add to quantity", "total quantity", "qty"],
        "name": ["product name", "name", "simple name", "card name"],
        "set_name": ["set name", "set", "expansion"],
        "set_code": ["set code", "code"],
        "card_number": ["number", "card number"],
        "rarity": ["rarity"],
        "condition": ["condition"],
        "language": ["language"],
        "first_edition": ["printing", "edition", "first edition", "1st edition"],
        "purchase_price": ["purchase price", "price", "tcg market price", "market price"],
        "storage_location": ["storage", "storage location", "binder", "folder"],
        "purchase_date": ["purchase date", "date"],
    },
    "neuron": {
        "name": ["card name", "name"],
        "card_id": ["card id", "konami id", "id"],
        "passcode": ["passcode", "password", "card passcode"],
        "set_code": ["set code", "card number", "set id"],
        "rarity": ["rarity"],
        "quantity": ["quantity", "count", "qty", "amount"],
        "condition": ["condition"],
        "language": ["language", "lang"],
        "first_edition": ["edition", "first edition", "1st edition"],
        "storage_location": ["storage", "storage location", "deck", "folder"],
        "purchase_price": ["purchase price", "price"],
        "purchase_date": ["purchase date", "date"],
    },
    "cardcluster": {
        "name": ["name", "card_name", "card name", "karte"],
        "set_code": ["set_code", "set code", "code", "setcode"],
        "rarity": ["rarity", "seltenheit"],
        "quantity": ["quantity", "amount", "count", "qty", "anzahl"],
        "condition": ["condition", "zustand"],
        "language": ["language", "lang", "sprache"],
        "first_edition": ["first_edition", "first edition", "1st edition", "edition", "auflage"],
        "storage_location": ["storage_location", "storage", "binder", "folder", "ordner"],
        "purchase_price": ["purchase_price", "price", "preis"],
        "market_value": ["market_value", "market price"],
        "purchase_date": ["purchase_date", "date"],
        "card_id": ["card_id", "passcode"],
    },
    "dragon_shield": {
        "storage_location": ["folder name", "folder", "binder"],
        "quantity": ["quantity", "qty"],
        "name": ["card name", "name"],
        "set_prefix": ["set code"],
        "set_name": ["set name", "set"],
        "card_number": ["card number", "number"],
        "condition": ["condition"],
        "first_edition": ["printing", "edition", "first edition"],
        "language": ["language"],
        "purchase_price": ["price bought", "purchase price", "price"],
        "purchase_date": ["date bought", "purchase date", "date"],
        "rarity": ["rarity"],
    },
    "cardmarket": {
        "name": ["name", "article", "product name", "card name"],
        "set_name": ["expansion", "set", "set name"],
        "set_prefix": ["expansion code", "set prefix"],
        "set_code": ["set code"],
        "card_number": ["number", "collector number", "card number"],
        "rarity": ["rarity"],
        "condition": ["condition"],
        "language": ["language"],
        "first_edition": ["is first ed", "first edition", "1st edition", "edition"],
        "quantity": ["count", "amount", "quantity", "qty"],
        "purchase_price": ["price", "unit price", "purchase price"],
        "comment": ["comments", "comment"],
        "storage_location": ["storage", "storage location"],
        "purchase_date": ["purchase date", "date"],
    },
    "custom": {
        "name": ["name", "card_name", "card name", "title"],
        "card_id": ["card_id", "card id", "id"],
        "passcode": ["passcode", "password"],
        "set_code": ["set_code", "set code", "code"],
        "set_prefix": ["set_prefix", "set prefix", "prefix"],
        "card_number": ["card_number", "card number", "number"],
        "set_name": ["set_name", "set name", "set", "expansion"],
        "rarity": ["rarity", "set_rarity"],
        "image_id": ["image_id", "image id", "art_id"],
        "quantity": ["quantity", "qty", "count", "amount"],
        "condition": ["condition", "cond"],
        "language": ["language", "lang"],
        "first_edition": ["first_edition", "first edition", "1st edition", "edition", "printing"],
        "storage_location": ["storage_location", "storage location", "storage", "binder", "folder", "folder name"],
        "storage_position": ["storage_position", "storage position", "slot"],
        "purchase_price": ["purchase_price", "purchase price", "price", "price bought"],
        "priced_quantity": ["priced_quantity", "priced quantity"],
        "market_value": ["market_value", "market value", "market price"],
        "purchase_date": ["purchase_date", "purchase date", "date", "date bought"],
        "variant_id": ["variant_id"],
        "scanned_at": ["scanned_at"],
        "comment": ["comment", "comments", "notes"],
    },
}


class CsvColumnMapperAdapter(ImportAdapter):
    """
    Generic column-mapped CSV/TSV importer with automatic delimiter & preset detection.
    Supports presets for TCGPlayer, Yu-Gi-Oh! Neuron, Cardcluster, Dragon Shield,
    Cardmarket CSV, and custom column mappings.
    """

    format_name = "csv"

    def can_handle(self, content: bytes, filename: str = "") -> bool:
        lower = filename.lower()
        return lower.endswith((".csv", ".tsv"))

    @staticmethod
    def detect_delimiter(sample: str) -> str:
        first_line = sample.splitlines()[0] if sample.splitlines() else ""
        if "\t" in first_line and first_line.count("\t") >= first_line.count(","):
            return "\t"
        if ";" in first_line and first_line.count(";") > first_line.count(","):
            return ";"
        try:
            dialect = csv.Sniffer().sniff(sample[:4096], delimiters=",;\t")
            return dialect.delimiter
        except csv.Error:
            return ","

    @staticmethod
    def detect_preset(headers: List[str]) -> str:
        lower_set = {h.strip().lower() for h in headers if h}
        if {"folder name", "price bought"}.intersection(lower_set) or (
            "folder name" in lower_set and "card name" in lower_set
        ):
            return "dragon_shield"
        if {"product name", "add to quantity", "tcg market price", "simple name"}.intersection(lower_set):
            return "tcgplayer"
        if {"konami id", "passcode", "card passcode"}.intersection(lower_set):
            return "neuron"
        if {"is first ed", "expansion", "collector number"}.intersection(lower_set):
            return "cardmarket"
        if {"set_code", "first_edition"}.issubset(lower_set) or {"seltenheit", "anzahl"}.intersection(lower_set):
            return "cardcluster"
        return "custom"

    @staticmethod
    def _build_field_to_header_map(
        headers: List[str],
        preset: str,
        column_map: Optional[Dict[str, str]] = None,
    ) -> Dict[str, str]:
        lower_to_actual = {h.strip().lower(): h for h in headers if h and h.strip()}
        resolved: Dict[str, str] = {}

        preset_aliases = CSV_PRESETS.get(preset, CSV_PRESETS["custom"])
        fallback_aliases = CSV_PRESETS["custom"]

        # Apply preset aliases first, then custom fallback aliases
        for source_map in (preset_aliases, fallback_aliases):
            for canonical_field, candidates in source_map.items():
                if canonical_field in resolved:
                    continue
                for alias in candidates:
                    if alias in lower_to_actual:
                        resolved[canonical_field] = lower_to_actual[alias]
                        break

        # Explicit caller column_map overrides auto-detection
        if column_map:
            for canonical_field, header_name in column_map.items():
                if not header_name:
                    continue
                if header_name in headers:
                    resolved[canonical_field] = header_name
                elif header_name.strip().lower() in lower_to_actual:
                    resolved[canonical_field] = lower_to_actual[header_name.strip().lower()]

        return resolved

    def parse(
        self,
        content: bytes,
        filename: str = "",
        preset: Optional[str] = None,
        column_map: Optional[Dict[str, str]] = None,
        delimiter: Optional[str] = None,
        **kwargs: Any,
    ) -> AdapterParseResult:
        text = _decode_bytes(content)
        if not text.strip():
            return AdapterParseResult(
                failed_rows=[
                    FailedImportRow(
                        reason="CSV/TSV input is empty",
                        source_line=filename or "<csv>",
                    )
                ],
                source_format=self.format_name,
            )

        delim = delimiter or self.detect_delimiter(text)
        reader = csv.DictReader(io.StringIO(text), delimiter=delim)
        headers = [h for h in (reader.fieldnames or []) if h is not None]
        if not headers:
            return AdapterParseResult(
                failed_rows=[
                    FailedImportRow(
                        reason="CSV/TSV input has no header row",
                        source_line=filename or "<csv>",
                    )
                ],
                source_format=self.format_name,
            )

        active_preset = preset or self.detect_preset(headers)
        field_map = self._build_field_to_header_map(headers, active_preset, column_map=column_map)

        records: List[ImportRecord] = []
        failed_rows: List[FailedImportRow] = []

        for row_idx, row in enumerate(reader, start=2):
            # Skip completely blank rows
            if not any((v or "").strip() for v in row.values() if isinstance(v, str)):
                continue

            raw_line = delim.join((row.get(h) or "") for h in headers)

            def get_val(field: str) -> Optional[str]:
                col = field_map.get(field)
                if not col:
                    return None
                val = row.get(col)
                if val is None:
                    return None
                val = val.strip()
                return val if val != "" else None

            raw_qty = get_val("quantity")
            if raw_qty is None:
                qty = 1
            else:
                qty_parsed = _safe_int(raw_qty)
                if qty_parsed is None or qty_parsed <= 0:
                    failed_rows.append(
                        FailedImportRow(
                            reason=f"Invalid quantity '{raw_qty}'",
                            source_line=raw_line,
                            row_index=row_idx,
                            raw_data=dict(row),
                        )
                    )
                    continue
                qty = qty_parsed

            name = get_val("name")
            card_id = _safe_int(get_val("card_id"))
            passcode = get_val("passcode")
            raw_set_code = get_val("set_code")
            set_prefix = get_val("set_prefix")
            card_number = get_val("card_number")
            set_name = get_val("set_name")

            # Normalize set_code vs set_prefix + card_number
            set_code: Optional[str] = None
            if raw_set_code:
                if "-" in raw_set_code:
                    set_code = raw_set_code.upper()
                elif card_number:
                    if "-" in card_number:
                        set_code = card_number.upper()
                    else:
                        set_prefix = raw_set_code.upper()
                else:
                    set_prefix = raw_set_code.upper()
            elif set_prefix and card_number and "-" in card_number:
                set_code = card_number.upper()

            if card_id is None and not passcode and not name and not set_code and not (set_prefix and card_number):
                failed_rows.append(
                    FailedImportRow(
                        reason="Row missing card identifier (name, set_code, card_id, or passcode)",
                        source_line=raw_line,
                        row_index=row_idx,
                        raw_data=dict(row),
                    )
                )
                continue

            raw_rarity = get_val("rarity")
            rarity = normalize_rarity(raw_rarity) if raw_rarity else None
            raw_cond = get_val("condition")
            raw_lang = get_val("language")
            raw_first_ed = get_val("first_edition")

            # The edition has a column of its own, or stands in the condition (common in TCGPlayer).
            editions = editions_in(raw_first_ed or "") or editions_in(raw_cond or "")
            edition = editions[0] if len(editions) == 1 else None
            first_ed = edition == FIRST if editions else parse_bool(raw_first_ed, default=False)
            notes: List[str] = []
            if len(editions) > 1:
                notes.append(f"The file says both {' and '.join(editions)}; it is not taken as 1st Edition.")
                first_ed = False
            elif not editions and raw_first_ed and not (parse_bool(raw_first_ed, default=False) or not parse_bool(raw_first_ed, default=True)):
                notes.append(f"The edition {raw_first_ed[:40]!r} is not known; it is not taken as 1st Edition.")

            records.append(
                ImportRecord(
                    source_line=raw_line,
                    row_index=row_idx,
                    card_id=card_id,
                    passcode=passcode,
                    name=name,
                    set_code=set_code,
                    set_prefix=set_prefix,
                    card_number=card_number,
                    set_name=set_name,
                    rarity=rarity,
                    image_id=_safe_int(get_val("image_id")),
                    variant_id=get_val("variant_id"),
                    quantity=qty,
                    condition=normalize_condition(raw_cond),
                    language=normalize_language(raw_lang),
                    first_edition=first_ed,
                    edition_said=edition,
                    notes=notes,
                    storage_location=get_val("storage_location"),
                    purchase_price=parse_price(get_val("purchase_price")),
                    priced_quantity=_safe_int(get_val("priced_quantity")),
                    market_value=parse_price(get_val("market_value")),
                    purchase_date=get_val("purchase_date"),
                    comment=get_val("comment"),
                    raw_data=dict(row),
                )
            )

        return AdapterParseResult(
            records=records,
            failed_rows=failed_rows,
            source_format=f"csv:{active_preset}",
        )
