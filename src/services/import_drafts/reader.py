"""Turn a file or pasted text into draft rows. Nothing in the document is left out silently.

Every article becomes a row: cards, sealed products, accessories, and lines that look like
an article but cannot be read (``unread``). Other lines below a heading are listed in
``ignored_lines``.
"""

from __future__ import annotations

import csv
import io
import json
import logging
import os
import re
from collections import Counter
from datetime import date
from decimal import ROUND_HALF_UP, Decimal
from typing import Any, Dict, List, Optional, Tuple

import yaml

from src.core import rarities
from src.core.utils import normalize_card_name
from src.services.cardmarket_parser import CardmarketParser, OrderLine, parse_order_meta, section_kind
from src.services.import_drafts.model import MAX_ALTERNATIVES, Csv, Draft, Kind, Printing, Row
from src.services.import_drafts.pdf import UnreadablePdf, pdf_text
from src.services.import_drafts.shop_order import ShopLine, ShopOrder, record_of, shown
from src.services.import_drafts.which_printing import ask_again, of_ending
from src.services.importers.adapters import (
    CSV_PRESETS, OLDER_COLUMNS, OLDER_PRICE_NOT_IMPORTED, SHOWN_PRICE_NOT_IMPORTED, STORAGE_COLUMNS, CardmarketAdapter, CsvColumnMapperAdapter, JsonBackupAdapter, ScanExportAdapter, storages_of_lines,
)
from src.services.importers.models import (
    AdapterParseResult, AmbiguousImportItem, FailedImportRow, ImportRecord, ResolvedImportItem, normalize_condition,
    matching_rarities, normalize_language,
)
from src.services.importers.resolver import VariantResolver
from src.services.importers.traits import LIMITED, read_traits
from src.core.limited_editions import is_limited_edition_code
from src.services.ledger.money import MAX_MINOR, exponent, format_amount, parse_amount
from src.services.order_times import Moments
from src.services.sealed.products import type_from_text
from src.services.sealed.yugioh import CardInput, check_language

logger = logging.getLogger(__name__)

MAX_ROWS = 50_000
MAX_COPIES = 100_000
MAX_YAML = 3_000_000
ADDRESSES = "Names and addresses of the seller and the buyer: neither shown nor kept"
_MOMENTS = {"ordered": "Ordered", "paid": "Paid", "sent": "Sent", "arrived": "Arrived"}
SECRET, PRISMATIC = "Secret Rare", "Prismatic Secret Rare"
# Short forms that mean something else on Cardmarket than elsewhere.
_CARDMARKET_RARITY = {"PSCR": "Platinum Secret Rare"}
_REGION = re.compile(r"-(?:25TH|KR|JP|AE|CN|TC|SC)$")  # the set in a language of its own; the line names the language too
IDENTIFIERS = ("name", "set_code", "card_id", "passcode")
CSV_FIELDS = tuple(CSV_PRESETS["custom"])


class UnreadableSource(ValueError):
    """The file or text as a whole cannot be used."""


# --------------------------------------------------------------------------- values as people write them

_CURRENCIES = {"€": "EUR", "$": "USD", "£": "GBP", "¥": "JPY"}
_CURRENCY = re.compile(r"[€$£¥]|\b(?:EUR|USD|GBP|CHF|JPY|PLN|CZK|SEK|DKK|NOK|CAD|AUD)\b", re.IGNORECASE)


def currency_of(text: str) -> Optional[str]:
    found = _CURRENCY.search(text)
    return None if found is None else _CURRENCIES.get(found.group(), found.group().upper())


def read_price(text: str, currency: str) -> Tuple[Optional[int], str]:
    """``"1.234,56 EUR"`` -> ``(123456, "")``. What cannot be read for certain is ``None`` with the reason."""
    shown = f"The price {text.strip()[:40]!r}"
    if not text.strip():
        return None, ""
    said = currency_of(text)
    if said is not None and said != currency:
        return None, f"{shown} is not in {currency}; enter it."
    number = _CURRENCY.sub("", text).strip()
    if re.fullmatch(r"[0-9]{1,3}(?:[\s'][0-9]{3})+(?:[.,][0-9]+)?", number):  # "1 000,00"
        number = re.sub(r"[\s']", "", number)
    if not re.fullmatch(r"[0-9]{1,12}(?:[.,][0-9]+)*", number):
        return None, f"{shown} could not be read."
    marks = re.findall(r"[.,]", number)
    whole, decimals = number, ""
    if marks and (len(set(marks)) == 2 or len(marks) == 1):  # the last sign separates the decimals
        whole, decimals = number.rsplit(marks[-1], 1)
        if marks.count(marks[-1]) > 1:
            return None, f"{shown} could not be read."
        if len(marks) == 1 and len(decimals) == 3:
            return None, f"{shown} can be read in two ways; enter it."
    if any(len(group) != 3 for group in re.split(r"[.,]", whole)[1:]):
        return None, f"{shown} could not be read."
    digits = exponent(currency)
    if decimals[digits:].strip("0"):
        return None, f"{shown} has fractions of the smallest unit; enter it."
    value = int(re.sub(r"[.,]", "", whole) + decimals[:digits].ljust(digits, "0"))
    return (value, "") if value <= MAX_MINOR else (None, f"{shown} is too high.")


def read_number(value: Optional[float], currency: str) -> Tuple[Optional[int], str]:
    """An amount another program wrote as a number, for example an average price."""
    if value is None:
        return None, ""
    if not 0 <= value < 10 ** 10:  # also refuses "not a number"
        return None, f"The price {value} could not be read."
    exact = Decimal(str(value)).scaleb(exponent(currency))
    rounded = int(exact.quantize(Decimal(1), rounding=ROUND_HALF_UP))
    return rounded, "" if rounded == exact else f"The file says {value}; the price is rounded to {format_amount(rounded, currency)}."


def read_date(text: Optional[str]) -> Tuple[Optional[str], str]:
    """A date as ISO text; ``03/11/2026`` is not one date for certain."""
    if not text or not text.strip():
        return None, ""
    text = text.strip()
    parts, day = re.split(r"[-./]", text[:10]), None
    try:
        if len(parts) == 3 and len(parts[0]) == 4:
            day = date(*map(int, parts))
        elif len(parts) == 3 and len(parts[2]) == 4:
            first, second, year = map(int, parts)
            if "." in text or first > 12 or first == second:
                day = date(year, second, first)
            elif second > 12:
                day = date(year, first, second)
            else:
                return None, f"The date {text!r} can be read in two ways; enter it."
    except ValueError:
        pass
    return (day.isoformat(), "") if day else (None, f"The date {text[:40]!r} could not be read.")


def read_moment(text: Optional[str]) -> Tuple[Optional[str], str]:
    """``"03.11.2026 14:02"`` -> ``"2026-11-03T14:02"``; without a time only the day."""
    day, note = read_date(text and re.split(r",?\s+(?=\d{1,2}:)", text)[0].replace(" ", ""))
    time = re.search(r"\s(\d{1,2}):(\d\d)(?::\d\d)?$", text or "")
    if day is None or time is None:
        return day, note
    if int(time.group(1)) > 23 or int(time.group(2)) > 59:
        return day, f"The time of {text!r} could not be read."
    return f"{day}T{int(time.group(1)):02d}:{time.group(2)}", note


def decode(content: bytes) -> str:
    if content[:2] in (b"\xff\xfe", b"\xfe\xff"):
        return content.decode("utf-16", "replace")
    for encoding in ("utf-8-sig", "cp1252"):
        try:
            return content.decode(encoding)
        except UnicodeDecodeError:
            continue
    return content.decode("latin-1")


# --------------------------------------------------------------------------- which kind of source


def read_source(draft: Draft, content: bytes, resolver: VariantResolver, column_map: Optional[dict] = None,
                preset: Optional[str] = None, separator: Optional[str] = None, kind: Optional[Kind] = None) -> bytes:
    """Fill ``draft`` from its source and return what of the source is kept: an order without the addresses in it. Called again when the owner maps the columns of a CSV file.
    ``kind``: said by a person; otherwise the file name and the content decide."""
    draft.rows, draft.ignored_lines, draft.warnings, draft.csv, draft.state = [], [], [], None, "ready"
    draft.price_note = None
    draft.order.unclear = []
    try:
        kept = _read(draft, content, resolver, column_map, preset, separator, kind)
    except UnreadableSource:
        raise
    except UnreadablePdf as exc:
        raise UnreadableSource(str(exc)) from None
    except (csv.Error, ValueError, TypeError, KeyError, AttributeError, OverflowError, RecursionError) as exc:
        logger.warning("Import source of kind %s could not be read", draft.kind, exc_info=True)
        raise UnreadableSource(f"this file does not have the form that was expected ({type(exc).__name__})") from None
    _not_too_many(len(draft.rows))
    for row in draft.rows:
        _within_limits(row)
    return content if kept is None else kept.encode("utf-8", "replace")


def _not_too_many(rows: int) -> None:
    """Asked before the rows are matched, which takes most of the time."""
    if rows > MAX_ROWS:
        raise UnreadableSource(f"more than {MAX_ROWS} rows; split the file")


def _read(draft: Draft, content: bytes, resolver: VariantResolver, column_map: Optional[dict], preset: Optional[str],
          separator: Optional[str], kind: Optional[Kind]) -> Optional[str]:
    lower = draft.filename.lower()
    if lower.endswith((".xlsx", ".xls", ".ods", ".numbers")) or content[:4] in (b"PK\x03\x04", b"\xd0\xcf\x11\xe0"):
        raise UnreadableSource("this is a spreadsheet; save it as CSV there and choose that file")
    if lower.endswith(".pdf") or content[:5] == b"%PDF-":
        if kind not in (None, "cardmarket_order"):
            raise UnreadableSource("a PDF can only be read as a Cardmarket order")
        text, empty = pdf_text(content)
        if not text.strip():
            raise UnreadableSource("this PDF contains no text (perhaps it is a scan)")
        if empty:
            draft.warnings.append(f"No text was found on page {', '.join(map(str, empty))}; check whether something is missing.")
        return _read_order(draft, text, resolver)
    text = decode(content).replace("\x00", "")
    if not text.strip():
        raise UnreadableSource("there is nothing to import")
    said, kind = kind, kind or _kind_of(lower, text)
    if kind in ("collection_backup", "scan_export"):
        _read_backup(draft, text, resolver, kind if said else None)
    elif kind == "csv":
        _read_csv(draft, text, resolver, column_map, preset, separator)
    elif kind == "cardmarket_order":
        return _read_order(draft, text, resolver)
    elif kind == "shop_order":
        _read_shop_order(draft, ShopOrder.model_validate_json(text), resolver)
    else:
        draft.kind = "card_list"
        lines = [line.strip() for line in text.splitlines() if line.strip()]
        draft.ignored_lines = [line for line in lines if line.startswith(("#", "//"))]
        _not_too_many(len(lines) - len(draft.ignored_lines))
        parsed = CardmarketAdapter()._parse_wants_list(text)
        for record in parsed.records:  # brackets may hold a set's name instead of its code
            _codes_in_round_brackets(record, resolver)
            _set_in_brackets(record, resolver)
            prefix = resolver.prefix_of_set_name(record.set_prefix or record.set_code)
            if prefix:
                record.set_prefix, record.set_code = prefix, None
        _add_records(draft, parsed, resolver)
    return None


def _kind_of(lower: str, text: str) -> Kind:
    if lower.endswith((".json", ".yaml", ".yml")) or (not lower and text.lstrip()[:1] in "{["):
        return "collection_backup"  # or a scan session: its content says which
    if lower.endswith((".csv", ".tsv")) or (not lower and not re.match(r"\s*\d+\s*x?\s", text) and _looks_like_csv(text)):
        return "csv"
    if any(line.strip().endswith(":") and section_kind(line) for line in text.splitlines()):
        return "cardmarket_order"
    return "card_list"


def _within_limits(row: Row) -> None:
    if row.quantity > MAX_COPIES:
        row.notes.append(f"The document says {row.quantity} copies; enter how many there are.")
        row.quantity = 0
    for name, limit in (("name", 300), ("storage", 200)):
        value = getattr(row, name)
        if value and len(value) > limit:
            setattr(row, name, value[:limit])
            row.notes.append(f"The {name} is longer than {limit} characters and was cut.")
    row.source_text, row.comment = row.source_text[:2000], row.comment and row.comment[:500]


def _looks_like_csv(text: str) -> bool:
    first = text.strip().splitlines()[0]
    separator = CsvColumnMapperAdapter.detect_delimiter(text)
    columns = [c.strip().strip('"') for c in first.split(separator)]
    known = {alias for preset in CSV_PRESETS.values() for names in preset.values() for alias in names}
    return len(columns) > 1 and sum(1 for c in columns if c.lower() in known) >= 2


# --------------------------------------------------------------------------- order documents


def _read_order(draft: Draft, text: str, resolver: VariantResolver) -> str:
    draft.kind = "cardmarket_order"
    text, had_addresses = CardmarketParser.without_addresses(text)
    if had_addresses:
        draft.ignored_lines.append(ADDRESSES)
    meta = parse_order_meta(text)
    order = draft.order
    order.platform, order.reference, order.seller = "cardmarket", meta.order_id, meta.seller or ""
    said = {name: _warned(draft, label, read_moment(meta.step_texts.get(name))) for name, label in _MOMENTS.items()}
    order.moments = Moments(**said, tracking=meta.tracking)
    draft.options.arrived = said["arrived"] is not None or not meta.not_arrived  # to begin with; a person can say otherwise
    # The entry goes by the day the money went, as before; only an order that is not paid yet goes by its own day.
    order.date = _warned(draft, "Date of the order", read_date(meta.date_text)) or (said["ordered"] or "")[:10] or None
    lines = CardmarketParser.parse_order(text)
    _not_too_many(sum(1 for line in lines if line.kind != "text"))
    currencies = Counter(currency_of(line.price_text) for line in lines if line.price_text)
    head = [currency_of(t) for name in ("total", "articles", "shipping") for t in meta.amount_texts.get(name, ())]
    order.currency = (currencies.most_common(1)[0][0] if currencies else None) or next(filter(None, head), "EUR")
    if len(currencies) > 1:
        draft.warnings.append(f"The articles are priced in several currencies; those not in {order.currency} have no price.")
    _read_totals(draft, meta.amount_texts)
    draft.options.record_purchase = True
    for line in lines:
        if line.kind == "text":
            draft.ignored_lines.append(line.text)
        else:
            draft.rows.append(_order_row(line, len(draft.rows) + 1, order.currency, resolver))
    ask_again(draft.rows, resolver)
    _line_prices(draft)
    copies = sum(row.quantity for row in draft.rows)
    if meta.contents is not None and meta.contents != copies:
        draft.warnings.append(f"The document says {meta.contents} articles, but {copies} were read. Check whether something is missing.")
    if not draft.rows:
        draft.warnings.append("No articles were found in this document.")
    return text


def _read_shop_order(draft: Draft, given: ShopOrder, resolver: VariantResolver) -> None:
    draft.kind, order = "shop_order", draft.order
    order.platform, order.seller, order.reference, order.currency = given.site.casefold(), given.seller, given.reference, given.currency
    order.moments = given.moments
    order.date = (given.moments.paid or given.moments.ordered or "")[:10] or None
    amounts = {name: None if text is None else parse_amount(text, given.currency)
               for name, text in (("shipping", given.shipping), ("fees", given.fees), ("total", given.total))}
    order.shipping, order.fees, order.stated_total = amounts["shipping"] or 0, amounts["fees"] or 0, amounts["total"]
    if amounts["shipping"] is None:
        order.unclear.append("shipping")
        draft.warnings.append("Shipping: the confirmation does not say what it cost.")
    draft.options.record_purchase = True
    for number, line in enumerate(given.lines, start=1):
        row = Row(id=number, kind=line.kind, source_text=shown(line, given.currency), name=line.name, quantity=line.quantity,
                  comment=line.comment, code=None if line.kind == "card" else line.code,
                  unit_amount=None if line.price is None else parse_amount(line.price, given.currency))
        if line.language or line.kind == "card":
            row.language = _language(row, line.language)
        if line.kind == "card":
            row.condition, row.first_edition = _condition(row, line.condition), line.first_edition
            _match(row, record_of(line, row.language or "EN"), resolver)
        draft.rows.append(row)


def match_card(row: Row, line: ShopLine, language: str, resolver: VariantResolver) -> None:
    """The printing of a card that somebody describes, or the choices and why there are several."""
    _match(row, record_of(line, language), resolver)
    if row.printing is not None and line.code:
        ask_again([row], resolver)


def _warned(draft: Draft, what: str, answer: Tuple[Any, str]) -> Any:
    value, note = answer
    if note:
        draft.warnings.append(f"{what}: {note}")
    return value


def _read_totals(draft: Draft, printed: Dict[str, List[str]]) -> None:
    """Shipping, fees and totals, read by the same rules as the rows. What is not certain stays open."""
    order, found = draft.order, {}
    for name, label in (("articles", "Value of the articles"), ("shipping", "Shipping"), ("fees", "Fees"), ("total", "Total")):
        texts = printed.get(name, [])
        values = [_warned(draft, label, read_price(text, order.currency)) for text in texts]
        if name != "fees" and len(set(values)) > 1 and None not in values:
            draft.warnings.append(f"{label}: the document names several amounts ({', '.join(texts)[:120]}); enter the right one.")
            values = [None]
        found[name] = None if None in values else sum(values) if name == "fees" else values[-1] if values else 0
        if name in ("shipping", "fees") and found[name] is None:
            order.unclear.append(name)
    order.shipping, order.fees = found["shipping"] or 0, found["fees"] or 0
    order.stated_articles = found["articles"] if printed.get("articles") else None
    order.stated_total = found["total"] if printed.get("total") else None


def _order_row(line: OrderLine, number: int, currency: str, resolver: VariantResolver) -> Row:
    row = Row(id=number, kind=line.kind, source_text=line.text, section=line.section, name=line.name,
              quantity=line.quantity, comment=line.comment, code=line.code)
    if line.kind == "unread":
        row.problem = "This line could not be read; say what it is, or leave it out."
        return row
    if re.search(r"\d \d", line.price_text):
        row.notes.append(f"The price {line.price_text!r} can be read in two ways; enter it.")
    else:
        row.unit_amount = _noted(row, read_price(line.price_text, currency))
    if line.language or line.card is not None:
        row.language = _language(row, line.language)
    if line.card is not None:
        card = line.card
        row.condition, row.first_edition, row.version_hint = card.set_condition, card.first_edition, card.version_hint
        if card.condition not in CardmarketParser.CONDITION_MAP:
            row.notes.append(f"The condition {card.condition!r} is not known; {row.condition} is assumed.")
        record = ImportRecord(name=card.name, set_prefix=_REGION.sub("", card.set_prefix), card_number=card.number, quantity=card.quantity,
                              rarity=_CARDMARKET_RARITY.get(card.rarity_abbr.upper(), card.set_rarity), language=row.language,
                              language_said=_known_language(line.language) is not None)
        _match(row, record, resolver)
        if row.problem and record.rarity == SECRET:
            _match_prismatic(row, record, resolver)
        of_ending(row, card.number, resolver)
    return row


def _match_prismatic(row: Row, record: ImportRecord, resolver: VariantResolver) -> None:
    """Cardmarket writes SER for the Prismatic Secret Rare too. It is that one if this card number has no other Secret Rare."""
    start, number = f"{(record.set_prefix or '').upper()}-", re.compile(rf"\D{re.escape(record.card_number or '')}$")
    here = {p.rarity for p in row.alternatives if p.set_code.upper().startswith(start) and number.search(p.set_code)}
    if PRISMATIC not in here or SECRET in here or row.alternatives_total > len(row.alternatives):
        return
    other = row.model_copy(deep=True, update={"problem": "", "alternatives": [], "alternatives_total": 0})
    _match(other, record.model_copy(update={"rarity": PRISMATIC}), resolver)
    if other.printing is not None:
        row.printing, row.problem, row.name, row.notes = other.printing, "", other.name, other.notes
        row.alternatives, row.alternatives_total = other.alternatives, other.alternatives_total


def _noted(row: Row, answer: Tuple[Any, str]) -> Any:
    value, note = answer
    if note:
        row.notes.append(note)
    return value


def _known_language(said: Optional[str]) -> Optional[str]:
    try:
        return check_language(normalize_language(said, default=""))
    except ValueError:
        return None


def _language(row: Row, said: Optional[str]) -> str:
    """The language in the form used everywhere. An unknown one is not taken over silently."""
    language = _known_language(said)
    if language is None and said and said.strip():
        row.notes.append(f"The language {said.strip()[:40]!r} is not known; EN is assumed.")
    return language or "EN"


def _codes_in_round_brackets(record: ImportRecord, resolver: VariantResolver) -> None:
    """"(NM, DE)" was taken for a set. If no set and no card is called so, it says what each part says anyway."""
    content = record.brackets_codes
    if not content or record.set_prefix != content:
        return
    parts = [part.strip() for part in re.split(r"[,;|/]", content) if part.strip()]
    if resolver.prefix_of_set_name(content) or resolver._lookup_by_normalized_name(content) or any(map(resolver.has_set_prefix, parts)):
        return
    said, record.set_prefix = read_traits([content]), None
    record.notes += said.twice
    raw = record.raw_data = dict(record.raw_data or {})
    for what in ("condition", "language"):
        value = getattr(said, what)
        if value and raw.get(what, value) != value:
            record.notes.append(f"The file says both {raw[what]} and {value}; neither is taken.")
            raw.pop(what)
            setattr(record, what, "Near Mint" if what == "condition" else "EN")
        elif value:
            raw[what] = value
            setattr(record, what, value)
    record.rarity = record.rarity or said.rarity


def _set_in_brackets(record: ImportRecord, resolver: VariantResolver) -> None:
    """A square bracket of a card list that is no condition, language, edition or rarity: the set, or unknown."""
    for content in record.brackets_unknown:
        if record.set_prefix or record.set_code:
            pass
        elif resolver.prefix_of_set_name(content) or resolver.has_set_prefix(content):
            record.set_prefix = content
            continue
        elif "-" in content and resolver._lookup_by_format_safe_set_code(content):
            record.set_code = content
            continue
        if record.raw_data and record.raw_data.get("condition"):
            record.notes.append(f"{content[:40]!r} in brackets is not known; nothing is taken from it.")
        else:
            record.notes.append(f"The condition {content[:40]!r} is not known; Near Mint is assumed.")


def _condition(row: Row, said: Optional[str]) -> str:
    condition = read_traits([said or ""]).condition or normalize_condition(said, default="")
    if said and said.strip() and not condition:
        row.notes.append(f"The condition {said.strip()[:40]!r} is not known; Near Mint is assumed.")
    return condition or "Near Mint"


def _check_edition(row: Row, said: Optional[str]) -> None:
    """A list or table can name an edition that the chosen printing was never printed in."""
    code = row.printing.set_code if row.printing else None
    if code and is_limited_edition_code(code):
        if row.first_edition:
            row.first_edition = False
            row.notes.append(f"{code} exists as a Limited Edition only, so it is not taken as 1st Edition.")
    elif said == LIMITED:
        row.notes.append(f"The file says Limited Edition, but {code} is not one; check the printing." if code
                         else "The file says Limited Edition; check that the printing is one.")


def _line_prices(draft: Draft) -> None:
    """Prices are per copy. If only "per line" fits the stated article value, they are divided."""
    stated, rows = draft.order.stated_articles, draft.rows
    if stated is None or any(r.unit_amount is None for r in rows) or sum(r.line_amount for r in rows) == stated:
        return
    if sum(r.unit_amount for r in rows) == stated and all(r.unit_amount % (r.quantity or 1) == 0 for r in rows):
        for row in rows:
            row.unit_amount //= row.quantity or 1
        draft.warnings.append("The prices in this document are for the whole line; they were divided by the copies.")


# --------------------------------------------------------------------------- files with records


def _table(text: str, separator: str) -> Tuple[List[str], List[List[str]]]:
    """Headers without gaps or repetitions, and the lines that are not empty."""
    lines = [line for line in csv.reader(io.StringIO(text, newline=""), delimiter=separator) if line]
    headers: List[str] = []
    for number, name in enumerate(lines[0], start=1):
        name, count = " ".join(name.split()) or f"Column {number}", 2
        while name in headers:
            name, count = f"{name} ({count})", count + 1
        headers.append(name)
    return headers, lines[1:]


def _read_csv(draft: Draft, text: str, resolver: VariantResolver, column_map: Optional[dict], preset: Optional[str],
              separator: Optional[str]) -> None:
    draft.kind = "csv"
    separator = separator or CsvColumnMapperAdapter.detect_delimiter(text)
    headers, lines = _table(text, separator)
    _not_too_many(len(lines))
    preset = preset or CsvColumnMapperAdapter.detect_preset(headers)
    if preset not in CSV_PRESETS:
        raise UnreadableSource(f"unknown preset; use one of {', '.join(CSV_PRESETS)}")
    given = {k: v for k, v in (column_map or {}).items() if v}
    unknown = [v for v in given.values() if v not in headers] + [k for k in given if k not in CSV_FIELDS]
    if unknown:
        raise UnreadableSource("unknown column or field: " + ", ".join(unknown))
    fields = CsvColumnMapperAdapter._build_field_to_header_map(headers, preset, column_map=given)
    for name in column_map or {}:  # an empty column: the owner says that the file does not have this field
        if name not in given:
            fields.pop(name, None)
    if "purchase_price" not in given and "market" in fields.get("purchase_price", "").lower():
        fields["market_value"] = fields.pop("purchase_price")  # a shop's market price is not what the owner paid
    shown = {name.strip().lower(): name for name in headers}
    # "Export as CSV" of the Cards page, also with columns moved, added or removed: known by names only it uses, and one of an
    # older version by nearly all of them. The "price" of that one is never taken as paid without somebody saying so.
    older = "price" in shown and "price_today" not in shown and len(OLDER_COLUMNS & set(shown)) >= len(OLDER_COLUMNS) - 2
    ours = older or bool({"price_today", "variant_id", "priced_quantity", "storage_type", "storage_layout"} & set(shown))
    described: List[str] = []
    if ours:
        for field_name, column in (("storage_location", "storage"), ("storage_position", "position"), ("purchase_price", "purchase_price")):
            if column in shown and field_name not in (column_map or {}):
                fields[field_name] = shown[column]
        lines = [[value[1:] if value[:1] == "'" and value[1:2] in tuple("=+-@\t\r") else value for value in line] for line in lines]
        described = [shown[column] for column in STORAGE_COLUMNS if column in shown]
    if older and "purchase_price" not in given:
        for name in ("purchase_price", "market_value"):
            if fields.get(name) == shown["price"]:
                del fields[name]
        if "purchase_price" not in fields:
            draft.price_note = OLDER_PRICE_NOT_IMPORTED
            draft.warnings.append(draft.price_note)
    draft.csv = Csv(headers=headers, separator=separator, preset=preset, column_map=fields, total_rows=len(lines),
                    sample_rows=[dict(zip(headers, line)) for line in lines[:5]])
    unused = [name for name in headers if name not in fields.values() and name not in described]
    if unused:
        draft.warnings.append(f"These columns are not used: {', '.join(unused)[:500]}.")
    if "quantity" not in fields:
        draft.warnings.append("No column says how many copies; every line counts as one.")
    if not any(name in fields for name in IDENTIFIERS) and not {"set_prefix", "card_number"} <= set(fields):
        draft.state = "needs_columns"
        return
    own_currency = _csv_currency(draft, fields, headers, lines, "USD" if preset == "tcgplayer" else "EUR")
    failed, table = [], io.StringIO(newline="")
    writer = csv.writer(table)
    # Our own names as headers: the adapter then uses exactly the columns shown in ``column_map``.
    writer.writerow(list(fields))
    for index, line in enumerate(lines, start=2):
        if len(line) > len(headers):
            failed.append(FailedImportRow(row_index=index, source_line=separator.join(line),
                                          reason=f"This line has {len(line)} values, but the file has {len(headers)} columns."))
            line = []
        values = dict(zip(headers, line))
        # A blank first cell keeps the numbering: the adapter counts the line and skips it.
        writer.writerow([values.get(column, "") for column in fields.values()])
    parsed = CsvColumnMapperAdapter().parse(table.getvalue().encode("utf-8", "replace"), "table.csv", preset="custom",
                                            delimiter=",", column_map={name: name for name in fields})
    for entry in [*parsed.records, *parsed.failed_rows]:
        entry.source_line = _csv_line(lines[entry.row_index - 2], separator)
    parsed.failed_rows += failed
    if ours:
        for record in parsed.records:
            record.allow_unlisted_variant = True  # it was in a collection
        storages, broken = storages_of_lines([{name.strip().lower(): value for name, value in zip(headers, line)} for line in lines])
        parsed.failed_rows += [entry.model_copy(update={"row_index": len(lines) + 2}) for entry in broken]
        _add_storages(draft, storages)
    _add_records(draft, parsed, resolver, own_currency, exact=ours and separator == ",")  # we write no other separator


def _csv_line(values: List[str], separator: str) -> str:
    """As it can be read again: values with a separator in quotes."""
    out = io.StringIO(newline="")
    csv.writer(out, delimiter=separator, lineterminator="").writerow(values)
    return out.getvalue()


def _csv_currency(draft: Draft, fields: Dict[str, str], headers: List[str], lines: List[List[str]], usual: str) -> bool:
    """The currency of the prices that name none. True: the prices have to keep the one each of them names."""
    columns = [headers.index(fields[name]) for name in ("purchase_price", "market_value") if name in fields]
    found = Counter(currency_of(line[c]) for line in lines for c in columns if c < len(line) and re.search(r"\d", line[c]))
    silent = found.pop(None, 0)
    draft.order.currency = usual if silent or not found else found.most_common(1)[0][0]
    foreign = set(found) - {draft.order.currency}
    if silent and foreign:  # those without a sign can be in the usual currency, or somebody left the sign out
        draft.order.unclear.append("currency")
    return bool(foreign)


class _PlainYaml(yaml.SafeLoader):
    """References inside a file can blow it up to any size, and a collection needs none."""

    def compose_node(self, parent: Any, index: Any) -> Any:
        if self.check_event(yaml.AliasEvent):
            raise UnreadableSource("this YAML file uses references (*name), which are not read")
        return super().compose_node(parent, index)


def _read_backup(draft: Draft, text: str, resolver: VariantResolver, kind: Optional[Kind]) -> None:
    lower = draft.filename.lower()
    if lower.endswith((".yaml", ".yml")) or (kind and not lower.endswith(".json") and text.lstrip()[:1] not in "{["):
        if len(text) > MAX_YAML:
            raise UnreadableSource(f"the YAML file is larger than {MAX_YAML // 1_000_000} MB; use JSON")
        try:
            data = yaml.load(text, _PlainYaml)
        except yaml.YAMLError:
            raise UnreadableSource("this is not a valid YAML file") from None
    else:
        try:
            data = json.loads(text)
        except json.JSONDecodeError as exc:
            raise UnreadableSource(f"this is not a valid JSON file (line {exc.lineno})") from None
    name = (os.path.splitext(draft.filename)[0] or "pasted") + ".json"
    content = json.dumps(data, ensure_ascii=False, default=str).encode("utf-8", "replace")
    scans = ScanExportAdapter().can_handle(content, name)
    if kind and scans != (kind == "scan_export"):
        raise UnreadableSource("this is a scan session, not a backup" if scans else "this is not a scan session")
    if scans:
        draft.kind, adapter = "scan_export", ScanExportAdapter()
    else:
        draft.kind, adapter = "collection_backup", JsonBackupAdapter()
    parsed = adapter.parse(content, name)
    if not parsed.records and not parsed.storage_definitions and not (scans and parsed.failed_rows):  # open scans are listed
        raise UnreadableSource(parsed.failed_rows[0].reason if parsed.failed_rows else "there is nothing to import")
    _add_storages(draft, parsed.storage_definitions)
    if SHOWN_PRICE_NOT_IMPORTED in parsed.warnings:
        draft.price_note = SHOWN_PRICE_NOT_IMPORTED
    _add_records(draft, parsed, resolver)


def _add_storages(draft: Draft, storages: List[Any]) -> None:
    for storage in storages:
        draft.rows.append(Row(id=len(draft.rows) + 1, kind="storage", name=storage.name, storage=storage.name, quantity=0,
                              source_text=json.dumps(storage.model_dump(exclude_none=True), ensure_ascii=False)))


def _add_records(draft: Draft, parsed: AdapterParseResult, resolver: VariantResolver, own_currency: bool = False,
                 exact: bool = False) -> None:
    """``exact``: a table of ours, which writes amounts as they are kept."""
    draft.warnings += parsed.warnings
    _not_too_many(len(parsed.records) + len(parsed.failed_rows))
    currency = draft.order.currency
    for entry in sorted([*parsed.records, *parsed.failed_rows], key=lambda e: e.row_index or 0):  # as in the file
        number = len(draft.rows) + 1
        if not isinstance(entry, ImportRecord):
            draft.rows.append(Row(id=number, kind="unread", source_text=entry.source_line, problem=entry.reason,
                                  line=entry.row_index if draft.kind == "csv" else None))
            continue
        said = entry.raw_data or {}
        row = Row(id=number, kind="card", source_text=entry.source_line, name=entry.name or "", quantity=entry.quantity,
                  first_edition=entry.first_edition, storage=entry.storage_location, comment=entry.comment,
                  code=entry.set_prefix, priced_quantity=entry.priced_quantity if (entry.priced_quantity or 0) >= 0 else None)
        row.notes += entry.notes
        row.language = entry.language = _language(row, _text(said.get("language", entry.language)))
        row.condition = _condition(row, _text(said.get("condition", entry.condition)))
        row.purchase_date = _noted(row, read_date(_text(entry.purchase_date)))
        if draft.kind == "csv":
            row.line = entry.row_index
            for name, field in (("unit", "purchase_price"), ("market", "market_value")):
                text = said.get(field) or ""
                named = currency_of(text) if own_currency else None
                number = float(text) if exact and re.fullmatch(r"\s*\d+(\.\d+)?\s*", text) else None
                if number is not None:
                    value, note = read_number(number or None, currency)  # 0 is "not known"
                    if value is not None:
                        setattr(row, f"{name}_exact", number)
                else:
                    value, note = read_price(text, named or currency)
                setattr(row, f"{name}_amount", value)
                setattr(row, f"{name}_currency", named)
                if note:
                    row.notes.append(note if name == "unit" else note.replace("The price", "The market price", 1))
            if "quantity" in said and not (said["quantity"] or "").strip():
                row.notes.append("The number of copies is empty; 1 is assumed.")
            row.scanned_at = _text(said.get("scanned_at")) or None
        else:  # these files write 0 for "not known"
            for name, number in (("unit", entry.purchase_price or None), ("market", entry.market_value or None)):
                value, note = read_number(number, currency)
                setattr(row, f"{name}_amount", value)
                if value is None:
                    _noted(row, (None, note))
                else:
                    setattr(row, f"{name}_exact", number)
            row.scanned_at = _text(said.get("scanned_at")) or None
        row.storage_position = _text(said.get("storage_position")) or None
        _match(row, entry, resolver)
        if draft.kind in ("csv", "card_list"):  # a backup and a scan session say what is there
            _check_edition(row, entry.edition_said)
        draft.rows.append(row)


def _text(value: Any) -> Optional[str]:
    return None if value is None else str(value)


# --------------------------------------------------------------------------- matching cards


def _match(row: Row, record: ImportRecord, resolver: VariantResolver) -> None:
    found = resolver.resolve_record(record)
    if isinstance(found, ResolvedImportItem):
        card = resolver._lookup_card_by_id(found.card_id)
        known = {p.variant_id: p for p in printings(resolver, card)}
        chosen = known.get(found.variant_id) or Printing(
            card_id=found.card_id, variant_id=found.variant_id, name=found.card_name, set_code=found.set_code,
            rarity=found.rarity, image_id=found.image_id)
        same = [p for p in known.values() if p.set_code == found.set_code]
        row.problem = _doubt(record, chosen, resolver) or _unusable(chosen)
        if row.problem:
            named = resolver._lookup_by_normalized_name(record.name) if record.name else None
            of_name = printings(resolver, named) if named is not None and named.id != chosen.card_id else []
            _offer(row, [chosen, *of_name, *(p for p in known.values() if p.variant_id != chosen.variant_id)])
            return
        row.printing = chosen
        if record.name and not _same_name(record.name, chosen.name) and resolver._lookup_by_normalized_name(record.name) is None:
            row.notes.append(f"The document calls it {record.name[:120]!r}.")
        if record.set_code and record.set_code.strip().upper() != chosen.set_code.upper():
            row.notes.append(f"The document says {record.set_code.strip()[:40]}; the catalog knows it as {chosen.set_code}.")
        row.name = chosen.name or row.name
        _offer(row, same if len(same) > 1 else [])
    elif isinstance(found, AmbiguousImportItem):
        _offer(row, [Printing(card_id=c.card_id, variant_id=c.variant_id, name=c.card_name, set_code=c.set_code,
                              set_name=c.set_name, rarity=c.rarity, image_id=c.image_id, in_catalog=c.in_catalog)
                     for c in found.candidates])
        row.problem = f"{len(found.candidates)} printings fit; choose one."
        if any(not c.in_catalog for c in found.candidates):
            row.problem = f"{found.reason}; choose the one on the card."
        if record.rarity and not matching_rarities(record.rarity, [c.rarity for c in found.candidates]):
            card = resolver._lookup_card_by_id(found.candidates[0].card_id)  # similar rarities only: offer every one
            offered = {p.variant_id: p for p in [*row.alternatives, *printings(resolver, card)]}
            _offer(row, list(offered.values()))
            row.problem = f"The rarity {record.rarity!r} is not known for this card number; choose the printing."
    else:
        row.problem = found.reason
        _offer(row, printings(resolver, resolver._lookup_by_normalized_name(record.name) if record.name else None))


def _offer(row: Row, found: List[Printing]) -> None:
    row.alternatives, row.alternatives_total = found[:MAX_ALTERNATIVES], len(found)


def _same_name(a: str, b: str) -> bool:
    return normalize_card_name(a) == normalize_card_name(b)


def _doubt(record: ImportRecord, chosen: Printing, resolver: VariantResolver) -> str:
    """The resolver falls back to the name when set or number lead nowhere. Such a match is only a
    suggestion: it must not be taken over as if the document said so."""
    prefix, number = chosen.set_code.upper().split("-", 1)[0], re.search(r"\d+$", chosen.set_code)
    if record.set_prefix and record.set_prefix.strip().upper() != prefix:
        return f"The document says set {record.set_prefix}, but this card is only known from other sets; choose the printing."
    said = re.search(r"\d+$", (record.card_number or "").strip())
    if said and number and int(said.group()) != int(number.group()):
        return f"The document says number {record.card_number}, which is another card; choose the printing."
    if record.rarity and record.rarity.strip() and not matching_rarities(record.rarity, [chosen.rarity]):
        return f"The rarity {record.rarity.strip()[:60]!r} is not known for this card number, only {chosen.rarity}; choose the printing."
    if record.set_name and not record.set_prefix and not record.set_code and chosen.set_name:
        ours, theirs = record.set_name.strip().lower(), chosen.set_name.lower()
        if ours not in theirs and theirs not in ours:
            return f"The document says {record.set_name}, this printing is from {chosen.set_name}; choose the printing."
    if record.name and not _same_name(record.name, chosen.name):
        other = resolver._lookup_by_normalized_name(record.name)
        if other is not None and other.id != chosen.card_id and not _same_name(other.name, chosen.name):
            return f"The name says {other.name}, the number says {chosen.name}; choose the printing."
    return ""


def _unusable(printing: Printing) -> str:
    try:
        CardInput(card_id=printing.card_id, variant_id=printing.variant_id, name=printing.name[:300],
                  set_code=printing.set_code, rarity=printing.rarity)
    except ValueError:
        return "The file describes this printing in a way that cannot be saved; choose the printing."
    return ""


def printings(resolver: VariantResolver, card: Any) -> List[Printing]:
    if card is None:
        return []
    out = {}
    for c in [*(resolver._to_candidate(card, s) for s in card.card_sets or [] if not rarities.is_junk(s.set_rarity)),
              *resolver.possible_printings(card)]:
        out.setdefault(c.variant_id, Printing(card_id=c.card_id, variant_id=c.variant_id, name=c.card_name, set_code=c.set_code,
                                              set_name=c.set_name, rarity=c.rarity, image_id=c.image_id, in_catalog=c.in_catalog))
    return list(out.values())


def table_lines(draft: Draft, content: bytes) -> List[List[str]]:
    """The lines of a table without its headings. ``Row.line`` counts from 2, as a spreadsheet does."""
    assert draft.csv is not None
    return _table(decode(content).replace("\x00", ""), draft.csv.separator)[1]


def product_type(row: Row) -> str:
    """What kind of sealed product a line most likely is, from its heading and name."""
    return type_from_text(f"{row.section} {row.name}")
