import re
import io
import logging
from typing import List, Dict, Optional, Any, Tuple
from dataclasses import dataclass

from src.core.constants import RARITY_ABBREVIATIONS

logger = logging.getLogger(__name__)


def _parse_cm_price(price_group: Optional[str]) -> Tuple[Optional[float], str]:
    if not price_group:
        return None, "EUR"
    raw = price_group.strip()
    currency_match = re.search(r'(EUR|USD|GBP|CHF|€|\$)', raw, re.IGNORECASE)
    currency = currency_match.group(1).upper() if currency_match else "EUR"
    if currency == "€":
        currency = "EUR"
    elif currency == "$":
        currency = "USD"
    num_str = re.sub(r'(EUR|USD|GBP|CHF|€|\$)', '', raw, flags=re.IGNORECASE).strip()
    if ',' in num_str and '.' in num_str:
        if num_str.rfind(',') > num_str.rfind('.'):
            num_str = num_str.replace('.', '').replace(',', '.')
        else:
            num_str = num_str.replace(',', '')
    elif ',' in num_str:
        num_str = num_str.replace(',', '.')
    try:
        return float(num_str), currency
    except ValueError:
        return None, currency


@dataclass
class ParsedRow:
    quantity: int
    name: str
    number: str
    language: str
    condition: str
    set_prefix: str
    rarity_abbr: str
    first_edition: bool
    original_line: str
    comment: Optional[str] = None # New field for comments
    purchase_price: Optional[float] = None
    currency: str = "EUR"

    # Derived/Resolved fields
    set_rarity: str = "" # Full rarity name
    set_condition: str = "" # Full condition name
    failure_reason: Optional[str] = None

@dataclass
class OrderMeta:
    """Order-level data of a Cardmarket purchase export (all optional)."""
    order_id: Optional[str] = None
    seller: Optional[str] = None
    order_date: Optional[str] = None  # YYYY-MM-DD
    article_value: Optional[float] = None
    shipping: Optional[float] = None
    fees: Optional[float] = None  # trustee service / payment fees
    total: Optional[float] = None
    currency: str = "EUR"


_META_ID = re.compile(r'(?:Order|Bestellung|Shipment|Sendung)\s*(?:ID|Nr\.?|number|#)?\s*[:#]?\s*#?\s*(\d{5,})', re.IGNORECASE)
_META_SELLER = re.compile(r'^(?:Seller|Verk(?:ä|ae)ufer)\s*:?\s+(.+?)\s*$', re.IGNORECASE)
_META_DATE_LABELLED = re.compile(r'(?:Date|Datum|Paid|Bezahlt|Bought|Gekauft)\s*(?:on|am)?\s*:?\s*(\d{1,2})[./](\d{1,2})[./](\d{4})', re.IGNORECASE)
_META_DATE_ISO = re.compile(r'(?:Date|Datum|Paid|Bezahlt)\s*:?\s*(\d{4})-(\d{2})-(\d{2})', re.IGNORECASE)
_META_AMOUNT = re.compile(r'([\d.,]+\s*(?:EUR|USD|GBP|CHF|€|\$))', re.IGNORECASE)


def parse_order_meta(text: str) -> OrderMeta:
    """Best-effort extraction of order id, seller, date and totals from an order export."""
    meta = OrderMeta()
    for raw in text.split('\n'):
        line = raw.strip()
        if not line:
            continue
        if meta.order_id is None:
            m = _META_ID.search(line)
            if m:
                meta.order_id = m.group(1)
        if meta.seller is None:
            m = _META_SELLER.match(line)
            if m:
                meta.seller = m.group(1).strip()
        if meta.order_date is None:
            m = _META_DATE_LABELLED.search(line)
            if m:
                meta.order_date = f"{m.group(3)}-{int(m.group(2)):02d}-{int(m.group(1)):02d}"
            else:
                m = _META_DATE_ISO.search(line)
                if m:
                    meta.order_date = f"{m.group(1)}-{m.group(2)}-{m.group(3)}"
        amount = _META_AMOUNT.search(line)
        if not amount:
            continue
        value, currency = _parse_cm_price(amount.group(1))
        lowered = line.lower()
        if lowered.startswith(("article value", "merchandise value", "artikelwert", "warenwert")):
            meta.article_value, meta.currency = value, currency
        elif lowered.startswith(("shipping", "versand")):
            meta.shipping = value
        elif lowered.startswith(("trustee service", "treuhandservice", "fees", "gebühren")):
            meta.fees = round((meta.fees or 0.0) + (value or 0.0), 2)
        elif lowered.startswith(("total", "gesamt")):
            meta.total, meta.currency = value, currency
    return meta


class CardmarketParser:

    # Mapping Cardmarket codes to internal full names
    CONDITION_MAP = {
        'M': 'Mint',
        'NM': 'Near Mint',
        'EX': 'Excellent',
        'GD': 'Good',
        'LP': 'Light Played',
        'PL': 'Played',
        'PO': 'Poor'
    }

    # Reverse mapping for rarities (Abbr -> Full Name)
    RARITY_MAP = {v: k for k, v in RARITY_ABBREVIATIONS.items()}
    RARITY_MAP['QSCR'] = 'Quarter Century Secret Rare'

    # Cardmarket Specific Mappings (Overrides)
    RARITY_MAP['SUR'] = 'Super Rare'
    RARITY_MAP['SCR'] = 'Secret Rare'
    RARITY_MAP['UTR'] = 'Ultimate Rare'
    RARITY_MAP['PSCR'] = 'Prismatic Secret Rare'
    RARITY_MAP['SER'] = 'Secret Rare'

    # Updated Regex:
    # 1. Number: \d{3} -> [A-Za-z0-9]+
    # 2. Condition: [A-Z]{1,2} to support 1-letter 'M' (Mint) as well as 2-letter codes
    # 3. Added optional Comment Group: (?:\s+(.+?))? before price
    # 4. Multi-currency price group consistent with _parse_cm_price
    LINE_REGEX = re.compile(
        r'^(\d+)\s+(.+?)\s+([A-Za-z0-9]+)\s+([A-Z]{2})\s+([A-Z]{1,2})\s+([A-Z0-9]+)\s+([A-Za-z0-9]+)(?:\s+(First Edition))?(?:\s+(.+?))?\s+([\d,.]+\s+(?:EUR|USD|GBP|CHF|€|\$|[A-Z]{3}))$'
    )

    # Known non-card summary/header lines inside the singles section
    SUMMARY_LINE_PREFIXES = (
        "Contents",
        "Article Value",
        "Shipping",
        "Total",
        "Trustee Service",
        "Unpaid:",
        "Paid:",
        "Merchandise Value",
        "Subtotal",
        "Page ",
    )

    @staticmethod
    def _extract_text(file_content: bytes, filename: str) -> str:
        text = ""
        if filename.lower().endswith('.pdf'):
            try:
                import pypdf
                reader = pypdf.PdfReader(io.BytesIO(file_content))
                for page in reader.pages:
                    text += (page.extract_text() or "") + "\n"
            except ImportError:
                raise ImportError("pypdf is required for PDF import. Please install it.")
            except Exception as e:
                logger.error(f"Error parsing PDF: {e}")
                raise ValueError(f"Failed to parse PDF: {e}")
        else:
            try:
                text = file_content.decode('utf-8')
            except UnicodeDecodeError:
                text = file_content.decode('latin-1')
        return text

    @staticmethod
    def parse_file(file_content: bytes, filename: str) -> List[ParsedRow]:
        """
        Parses a file (PDF or Text) and returns a list of ParsedRows.
        """
        text = CardmarketParser._extract_text(file_content, filename)
        return CardmarketParser.parse_text(text)

    @staticmethod
    def parse_file_with_failures(file_content: bytes, filename: str) -> Tuple[List[ParsedRow], List[ParsedRow]]:
        """
        Parses a file (PDF or Text) and returns (parsed_rows, failed_rows) with zero silent drops.
        """
        text = CardmarketParser._extract_text(file_content, filename)
        return CardmarketParser.parse_text_with_failures(text)

    @staticmethod
    def parse_text(text: str) -> List[ParsedRow]:
        rows, _ = CardmarketParser.parse_text_with_failures(text)
        return rows

    @staticmethod
    def parse_text_with_failures(text: str) -> Tuple[List[ParsedRow], List[ParsedRow]]:
        rows: List[ParsedRow] = []
        failed_rows: List[ParsedRow] = []
        lines = text.split('\n')

        parsing_singles = False

        for line in lines:
            line = line.strip()
            if not line:
                continue

            # Section detection
            if "Yugioh Singles:" in line:
                parsing_singles = True
                continue

            # Stop parsing if we hit another header while parsing singles
            # Heuristic: Line ends with ':' and is not the singles header
            if parsing_singles and line.endswith(":") and "Yugioh Singles:" not in line:
                parsing_singles = False
                continue

            # Only process lines if we are inside the singles section
            if not parsing_singles:
                continue

            # Skip known summary/metadata lines inside section (anchored to line start so card names like 'Total Defense Shogun' are never dropped)
            if any(line.startswith(prefix) for prefix in CardmarketParser.SUMMARY_LINE_PREFIXES):
                continue

            match = CardmarketParser.LINE_REGEX.match(line)
            if match:
                qty_str, name, number, lang, cond, prefix, rarity_abbr, first_ed_group, comment_group, price_group = match.groups()

                full_condition = CardmarketParser.CONDITION_MAP.get(cond, "Near Mint")
                full_rarity = CardmarketParser.RARITY_MAP.get(rarity_abbr, rarity_abbr)
                is_first_ed = bool(first_ed_group)
                unit_price, currency = _parse_cm_price(price_group)

                # Cleanup Name
                clean_name = re.sub(r'\s*\(V\.\d+\s*-\s*[^\)]+\)', '', name).strip()

                rows.append(ParsedRow(
                    quantity=int(qty_str),
                    name=clean_name,
                    number=number,
                    language=lang,
                    condition=cond,
                    set_condition=full_condition,
                    set_prefix=prefix,
                    rarity_abbr=rarity_abbr,
                    set_rarity=full_rarity,
                    first_edition=is_first_ed,
                    original_line=line,
                    comment=comment_group.strip() if comment_group else None,
                    purchase_price=unit_price,
                    currency=currency,
                ))
            else:
                logger.warning(f"Failed to parse Cardmarket singles line: {line}")
                failed_rows.append(ParsedRow(
                    quantity=0,
                    name="",
                    number="",
                    language="",
                    condition="",
                    set_prefix="",
                    rarity_abbr="",
                    first_edition=False,
                    original_line=line,
                    failure_reason="Unrecognized Cardmarket singles line format",
                ))

        return rows, failed_rows
