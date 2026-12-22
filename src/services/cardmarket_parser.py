import re
import io
import logging
from typing import List, Dict, Optional, Any, Tuple
from dataclasses import dataclass, field

from src.core import rarities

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
    version_hint: Optional[str] = None  # "V.2 - Common": which of several versions Cardmarket means

    # Derived/Resolved fields
    set_rarity: str = "" # Full rarity name
    set_condition: str = "" # Full condition name
    failure_reason: Optional[str] = None

@dataclass
class OrderLine:
    """One article of an order, whatever it is; nothing on the document is left out."""
    kind: str  # "card", "sealed", "accessory", "unread" (looks like an article) or "text" (does not)
    section: str
    text: str
    card: Optional[ParsedRow] = None
    quantity: int = 0
    name: str = ""
    language: Optional[str] = None
    code: Optional[str] = None  # expansion code as printed on the document
    comment: Optional[str] = None
    price: Optional[float] = None
    currency: str = "EUR"
    price_text: str = ""  # as printed; "1.000 EUR" is not one number for certain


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
    # The same as printed, for readers that must not guess: "03/11/2026", "1.000 EUR".
    date_text: str = ""
    # "Unpaid: 03.11.2026 14:02   Paid: ...   Sent: ...   Not yet arrived", by step: ordered, paid, sent, arrived.
    step_texts: Dict[str, str] = field(default_factory=dict)
    contents: Optional[int] = None  # "Contents 12 articles": how many copies there must be
    not_arrived: bool = False  # it says so: "Not yet arrived"
    tracking: Optional[str] = None
    amount_texts: Dict[str, List[str]] = field(default_factory=dict)  # articles, shipping, fees, total


_META_ID = re.compile(r'(?:Order|Bestellung|Shipment|Sendung|Purchase)\s*(?:ID|Nr\.?|number|#)?\s*[:#]?\s*#?\s*(\d{5,})', re.IGNORECASE)
_SELLER_WORDS = r'(?:Seller|Verk(?:ä|ae)ufer|Vendeur|Vendedor|Venditore)'
_BUYER_WORDS = r'(?:Buyer|K(?:ä|ae)ufer|Acheteur|Comprador|Acquirente)'
_META_SELLER = re.compile(rf'^{_SELLER_WORDS}\s*[:–-]?\s+(.+?)\s*$', re.IGNORECASE)
_META_PARTY = re.compile(rf'^(?:{_SELLER_WORDS}|{_BUYER_WORDS})\s*(?:[:–-]\s*)?(?:$|(?<=[\s:–-])\S)', re.IGNORECASE)
_SELLER_ALONE = re.compile(rf'^{_SELLER_WORDS}\s*[:–-]?$', re.IGNORECASE)
_BUYER_BESIDE = re.compile(rf'\s+{_BUYER_WORDS}\s*[:–-](?:\s.*)?$', re.IGNORECASE)  # both on one line
_META_TRACKING = re.compile(r'^(?:Tracking\s*(?:code|number|nummer|-?nr\.?)|Sendungs(?:nummer|verfolgung))\s*[:–-]?\s+(\S.*)$', re.IGNORECASE)
_STEP_WORDS = {"unpaid": "ordered", "unbezahlt": "ordered", "paid": "paid", "bezahlt": "paid", "sent": "sent", "versandt": "sent",
               "versendet": "sent", "arrived": "arrived", "angekommen": "arrived"}
_STEP = re.compile(r'\b(' + "|".join(_STEP_WORDS) + r')\s*:\s*(\d+[-./]\s?\d+[-./]\s?\d+(?:,?\s+\d{1,2}:\d\d(?::\d\d)?)?)', re.IGNORECASE)
# The state of the order at the top: "Arrived 09.11.2026 12:10". The line with all dates says the same again.
_STATE = re.compile(r'^(?:' + "|".join(_STEP_WORDS) + r')\s+\d+[-./]\d+[-./]\d+(?:\s+\d{1,2}:\d\d)?$', re.IGNORECASE)
_NOT_ARRIVED = re.compile(r"\bnot yet (?:arrived|sent|paid)\b|\bnoch nicht (?:angekommen|versandt|versendet|bezahlt)\b", re.IGNORECASE)
_CONTENTS = re.compile(r"^(?:Contents|Inhalt)\s*:?\s*([\d.,]+)\s*(?:articles?|artikel)$", re.IGNORECASE)
_MAX_ADDRESS = 30  # lines of both, if they stand side by side
_META_DATE_LABELLED = re.compile(r'\b(?:Date|Datum|Paid|Bezahlt|Bought|Gekauft)\s*(?:on|am)?\s*:?\s*(\d{1,2})[./](\d{1,2})[./](\d{4})', re.IGNORECASE)
_META_DATE_ISO = re.compile(r'\b(?:Date|Datum|Paid|Bezahlt)\s*:?\s*(\d{4})-(\d{2})-(\d{2})', re.IGNORECASE)
_META_DATE_TEXT = re.compile(r'\b(?:Date|Datum|Paid|Bezahlt|Bought|Gekauft)\s*(?:on|am)?\s*:?\s*(\d+[-./]\s?\d+[-./]\s?\d+)', re.IGNORECASE)
_HEAD_LABELS = (
    ("articles", ("article value", "merchandise value", "artikelwert", "warenwert")),
    ("shipping", ("shipping", "versand")),
    ("fees", ("trustee service", "treuhandservice", "fees", "gebühren")),
    ("total", ("total", "gesamt")),
)
_MONEY = r"(?:EUR|USD|GBP|CHF|JPY|PLN|CZK|SEK|DKK|NOK|CAD|AUD|€|\$|£|¥)"
_HEAD_AMOUNT = re.compile(rf"(?:{_MONEY}\s*-?\d[\d.,' ]*|-?\s*\d[\d.,' ]*{_MONEY}|\d[\d.' ]*,\d\d|\d[\d,' ]*\.\d\d)$", re.IGNORECASE)


def _head_amount(line: str) -> Optional[Tuple[str, str]]:
    """(what, amount as printed) of a line in the head or foot of an order; ``None`` if it names no amount."""
    line = " ".join(line.split())
    for name, labels in _HEAD_LABELS:
        label = next((one for one in labels if line.lower().startswith(one)), None)
        if label is not None:
            rest = line[len(label):].rsplit(":", 1)[-1].strip()
            found = _HEAD_AMOUNT.search(rest)
            if found is None:
                money = re.search(rf"\d\s*{_MONEY}|{_MONEY}\s*\d|^-?[\d.,' ]+$", rest, re.IGNORECASE)
                return (name, rest) if money else None
            text = found.group().strip()
            # "Zone 1 234,00 EUR": the 1 may belong to either; the whole text then says that it is unclear.
            return name, rest if text != rest and re.search(r"\d[ ']\d", text) else text
    return None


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
        for word, moment in _STEP.findall(line):
            meta.step_texts.setdefault(_STEP_WORDS[word.lower()], moment)
        contents = _CONTENTS.match(line)
        if contents and meta.contents is None:
            meta.contents = int(re.sub(r"\D", "", contents.group(1)) or 0)
        meta.not_arrived = meta.not_arrived or bool(_NOT_ARRIVED.search(line))
        if meta.tracking is None:
            m = _META_TRACKING.match(line)
            meta.tracking = m.group(1).strip()[:120] if m else None
        if not meta.date_text:
            m = _META_DATE_TEXT.search(line)
            meta.date_text = m.group(1) if m else ""
        printed = _head_amount(line)
        if printed:
            meta.amount_texts.setdefault(printed[0], []).append(printed[1])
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


_ACCESSORY = re.compile(r"sleeve|dice|\bdie\b|playmat|play mat|deck box|binder|album|coin|accessor|memorabilia|magazine|"
                        r"token pack|h(?:ü|ue)llen|w(?:ü|ue)rfel|spielmatte", re.IGNORECASE)
_SEALED = re.compile(r"booster|display|\bbox|\bdeck|\btin|promo product|bundle|special edition|\bcase|\bset|lot", re.IGNORECASE)
_VERSION = re.compile(r"\s*\((V\.\d+(?:\s*-\s*[^)]+)?)\)")
_PRICE_TAIL = r"([\d,.]+\s*(?:EUR|USD|GBP|CHF|€|\$))$"
# "1 Some Box EN CODE any comment 15,69 EUR"; the language must be a real one, names contain capitals too.
_ARTICLE = re.compile(r"^(\d+)x?\s+(.+?)\s+(EN|DE|FR|IT|ES|PT|JP|KR|AE|CN|TC|SC)\s+([A-Z0-9]{2,6})(?:\s+(.+?))?\s+" + _PRICE_TAIL)
_ARTICLE_PLAIN = re.compile(r"^(\d+)x?\s+(.+?)\s+" + _PRICE_TAIL)
_MAX_LINE = 600  # longer lines are no articles, and matching them would take long
_LANGUAGES = "EN|DE|FR|IT|ES|PT|JP|KO|KR|AE|CN|TC|SC"
# "2 Test Mage": the next article, not the rest of this one ("002 EN NM ..." or "3,00 EUR" would be).
_STARTS_ARTICLE = re.compile(rf"\d{{1,6}}x?\s+(?!(?:{_LANGUAGES})\s)(?!{_MONEY}$)\S")
_THOUSANDS = re.compile(r"(\d{1,3}(?: \d{3})*) (\d{3}(?:[.,]\d+)?\s*" + _MONEY + ")$")
_ORDER_SUMMARY = ("artikelwert", "warenwert", "versand", "gesamt", "treuhandservice", "inhalt", "zwischensumme",
                  "seite ", "unbezahlt", "bezahlt")


def _printed_price(line: str, price: str) -> str:
    """"... 1 000,00 EUR": the 1 can be part of the price or of the words before it, so both are kept."""
    found = _THOUSANDS.search(line)
    return found.group() if found else price


def section_kind(header: str) -> Optional[str]:
    """What the articles below a header are; ``None`` if the header is not about articles."""
    if "singles" in header.lower() or "einzelkarten" in header.lower():
        return "card"
    if _ACCESSORY.search(header):
        return "accessory"
    return "sealed" if header.lower().startswith("yugioh") or _SEALED.search(header) else None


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

    # Updated Regex:
    # 1. Number: \d{3} -> [A-Za-z0-9]+
    # 2. Condition: [A-Z]{1,2} to support 1-letter 'M' (Mint) as well as 2-letter codes
    # 3. Added optional Comment Group: (?:\s+(.+?))? before price
    # 5. Expansion: "IOC-KR" (the set in Korean) and "DCR-25TH" (a reprint) as well as "IOC"
    # 4. Multi-currency price group consistent with _parse_cm_price
    LINE_REGEX = re.compile(
        r'^(\d+)\s+(.+?)\s+([A-Za-z0-9]+)\s+([A-Z]{2})\s+([A-Z]{1,2})\s+([A-Z0-9]+(?:-[A-Z0-9]+)?)\s+([A-Za-z0-9]+)(?:\s+(First Edition))?(?:\s+(.+?))?\s+([\d,.]+\s+(?:EUR|USD|GBP|CHF|€|\$|[A-Z]{3}))$'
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
    def parse_card_line(line: str) -> Optional[ParsedRow]:
        """One line of the singles section, or ``None`` if it has another form."""
        match = CardmarketParser.LINE_REGEX.match(line)
        if not match:
            return None
        qty_str, name, number, lang, cond, prefix, rarity_abbr, first_ed, comment, price = match.groups()
        unit_price, currency = _parse_cm_price(price)
        version = _VERSION.search(name)
        known = rarities.find(rarity_abbr)
        return ParsedRow(
            quantity=int(qty_str),
            name=_VERSION.sub("", name).strip(),
            number=number,
            language=lang,
            condition=cond,
            set_condition=CardmarketParser.CONDITION_MAP.get(cond, "Near Mint"),
            set_prefix=prefix,
            rarity_abbr=rarity_abbr,
            set_rarity=known.name if known else rarity_abbr,
            first_edition=bool(first_ed),
            original_line=line,
            comment=comment.strip() if comment else None,
            purchase_price=unit_price,
            currency=currency,
            version_hint=version.group(1) if version else None,
        )

    @staticmethod
    def _article(line: str, section: str, kind: str) -> Optional[OrderLine]:
        if len(line) > _MAX_LINE:
            return None
        if kind == "card":
            card = CardmarketParser.parse_card_line(line)
            return None if card is None else OrderLine(
                "card", section, line, card, card.quantity, card.name, card.language, card.set_prefix, card.comment,
                card.purchase_price, card.currency, _printed_price(line, " ".join(line.split()[-2:])))
        match = _ARTICLE.match(line)
        if match:
            quantity, name, language, code, comment, price = match.groups()
        else:
            match = _ARTICLE_PLAIN.match(line)
            if not match:
                return None
            (quantity, name, price), language, code, comment = match.groups(), None, None, None
        amount, currency = _parse_cm_price(price)
        if amount is None:
            return None
        return OrderLine(kind, section, line, None, int(quantity), name, language, code, comment, amount, currency,
                         _printed_price(line, price))

    @staticmethod
    def without_addresses(text: str) -> Tuple[str, bool]:
        """The text without the lines below "Seller" and "Buyer" and without the buyer; whether there were any. They hold
        names and addresses of people, which nobody needs here, so they are neither shown nor kept."""
        out, left, below = [], 0, False
        lines = text.splitlines()
        for raw in lines:
            line = " ".join(raw.split())
            if _META_PARTY.match(line):
                left, seller = _MAX_ADDRESS, _BUYER_BESIDE.sub("", line)
                below = bool(_SELLER_ALONE.match(seller))  # the name stands on the next line
                if not below and _META_SELLER.match(seller):
                    out.append(raw if seller == line else seller)
                continue
            if left and line:
                lowered = line.lower()
                if _STEP.search(line) or _META_ID.match(line) or _META_DATE_TEXT.match(line) or _META_TRACKING.match(line) \
                        or (line.endswith(":") and section_kind(line)) or CardmarketParser._article(line, "", "card") \
                        or any(lowered.startswith(p.lower()) for p in CardmarketParser.SUMMARY_LINE_PREFIXES + _ORDER_SUMMARY):
                    left, below = 0, False
                else:
                    left -= 1
                    if below:
                        out.append(f"Seller - {line}")
                        below = False
                    continue
            out.append(raw)
        return "\n".join(out), len(out) < len(lines)

    @staticmethod
    def parse_order(text: str) -> List[OrderLine]:
        """Every article of an order document: cards, sealed products, accessories, and what could
        not be read. A line wrapped by the document is put together. Lines that are neither an
        article nor a known part of the head or foot are ``text``."""
        out: List[OrderLine] = []
        section, kind = "", None
        lines = [" ".join(raw.split()) for raw in text.splitlines()]
        index = 0
        while index < len(lines):
            line = lines[index]
            index += 1
            if not line:
                continue
            if line.endswith(":") and not line[0].isdigit():
                section, kind = line[:-1].strip(), section_kind(line)
                if kind is None:
                    out.append(OrderLine("text", "", line[:_MAX_LINE]))
                continue
            lowered = line.lower()
            if any(lowered.startswith(p.lower()) for p in CardmarketParser.SUMMARY_LINE_PREFIXES + _ORDER_SUMMARY):
                if any(lowered.startswith(label) for _, labels in _HEAD_LABELS for label in labels) and _head_amount(line) is None:
                    out.append(OrderLine("text", section, line[:_MAX_LINE]))
                continue
            article = CardmarketParser._article(line, section, kind or "sealed")
            if article is None and kind is not None:
                for extra in (1, 2):
                    part = lines[index:index + extra]
                    if len(part) < extra or not part[-1] or part[-1].endswith(":") or _STARTS_ARTICLE.match(part[-1]) \
                            or CardmarketParser._article(part[-1], section, kind):
                        break
                    joined = CardmarketParser._article(" ".join([line, *part]), section, kind)
                    if joined is not None:
                        article, index = joined, index + extra
                        break
            if article is not None and kind is not None:
                out.append(article)
            elif article is not None:  # outside every known section
                out.append(OrderLine("unread", section, line))
            elif kind is None:
                if not (_META_ID.search(line) or _META_SELLER.match(line) or _META_DATE_TEXT.search(line) or _STATE.match(line)
                        or _META_TRACKING.match(line)):
                    out.append(OrderLine("text", section, line[:_MAX_LINE]))
            else:
                looks = line[0].isdigit() or re.search(_PRICE_TAIL, line)
                out.append(OrderLine("unread" if looks else "text", section, line[:_MAX_LINE]))
        return out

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

            row = CardmarketParser.parse_card_line(line)
            if row is not None:
                rows.append(row)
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
