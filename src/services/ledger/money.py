"""Exact money arithmetic for the ledger: integer minor units (cents), never floats.

Rounding rule (the only one):

* Amounts are entered in whole minor units, as plain decimal text ("1234.50"). What could be
  read in two ways ("1.000", "1,50") is refused; importers convert their own format first.
* Dividing an amount uses the largest-remainder method: every part gets its share
  rounded down to a whole cent, and the cents left over go one by one to the parts with
  the largest remainders (equal remainders: the earlier part first). The parts
  therefore always add up to the whole.
* Dividing a lot of ``n`` equal copies gives the first copies one cent more until the
  remainder is used up; copies leave a lot in that order.
* Converting to the base currency rounds a transaction's total once, half up, and then
  divides the converted total as above.
"""

from __future__ import annotations

import re
from decimal import ROUND_HALF_UP, Decimal
from typing import List, Optional, Sequence, Union

BASE_CURRENCY = "EUR"
MAX_MINOR = 10 ** 12
_AMOUNT = re.compile(r"(-?)([0-9]{1,12})(?:\.([0-9]{1,10}))?")
_RATE = re.compile(r"[0-9]{1,7}(?:\.[0-9]{1,12})?")
_NO_MINOR_UNIT = frozenset({"JPY", "KRW"})
# The codes of ISO 4217, with those of the list of rates that ended since 1999.
CURRENCIES = frozenset("""
AED AFN ALL AMD ANG AOA ARS AUD AWG AZN BAM BBD BDT BGN BHD BIF BMD BND BOB BRL BSD BTN BWP BYN BYR BZD CAD CDF CHF CLP CNY COP
CRC CUP CVE CYP CZK DJF DKK DOP DZD EEK EGP ERN ETB EUR FJD FKP GBP GEL GHS GIP GMD GNF GTQ GYD HKD HNL HRK HTG HUF IDR ILS INR
IQD IRR ISK JMD JOD JPY KES KGS KHR KMF KPW KRW KWD KYD KZT LAK LBP LKR LRD LSL LTL LVL LYD MAD MDL MGA MKD MMK MNT MOP MRO MRU
MTL MUR MVR MWK MXN MYR MZN NAD NGN NIO NOK NPR NZD OMR PAB PEN PGK PHP PKR PLN PYG QAR ROL RON RSD RUB RWF SAR SBD SCR SDG SEK
SGD SHP SIT SKK SLE SLL SOS SRD SSP STD STN SVC SYP SZL THB TJS TMT TND TOP TRL TRY TTD TWD TZS UAH UGX USD UYU UZS VED VEF VES
VND VUV WST XAF XCD XCG XOF XPF XTS XXX YER ZAR ZMW ZWG ZWL""".split())

AmountInput = Union[str, int, float, Decimal]


class MoneyError(ValueError):
    """An amount or exchange rate that cannot be recorded exactly."""


def real_currency(code: str) -> str:
    """The code itself, if there is such a currency; any three letters are not one."""
    if code not in CURRENCIES:
        raise MoneyError(f"{code[:20]!r} is not a currency, such as EUR or USD")
    return code


def exponent(currency: str) -> int:
    return 0 if currency in _NO_MINOR_UNIT else 2


def parse_amount(value: AmountInput, currency: str = BASE_CURRENCY, *, allow_negative: bool = False) -> int:
    """``"12.34"`` -> ``1234``. Refuses fractions of a cent, and anything that is not plainly one number."""
    if isinstance(value, bool):
        raise MoneyError("an amount must be a number such as 12.34")
    text = str(value).strip(" ")
    shown = repr(text if len(text) <= 40 else text[:40] + "...")
    found = _AMOUNT.fullmatch(text)
    if found is None:
        hint = "; write the decimals after a dot and leave out other separators" if re.search(r"[0-9][.,' ][0-9]", text) else ""
        raise MoneyError(f"{shown} is not an amount such as 1234.50{hint}")
    sign, whole, decimals = found.groups()
    digits = exponent(currency)
    if decimals is not None and len(decimals) == 3:
        raise MoneyError(f"{shown} can be read in two ways; write {whole}{decimals} or {whole}"
                         + (f".{decimals[:digits]}" if digits else ""))
    if decimals is not None and decimals[digits:].strip("0"):
        raise MoneyError(f"{shown} has fractions of the smallest {currency} unit; enter the exact line total")
    minor = int(whole + (decimals or "")[:digits].ljust(digits, "0"))
    if sign and minor and not allow_negative:
        raise MoneyError("amount must not be negative")
    if minor > MAX_MINOR:
        raise MoneyError("amount is too large")
    return -minor if sign else minor


def format_amount(minor: Optional[int], currency: str = BASE_CURRENCY) -> Optional[str]:
    """``1234`` -> ``"12.34"``; ``None`` (unknown) stays ``None``."""
    if minor is None:
        return None
    digits = exponent(currency)
    return f"{Decimal(minor).scaleb(-digits):.{digits}f}"


def parse_rate(value: AmountInput) -> str:
    """Validate an exchange rate (base units per one unit of the currency), kept as text."""
    text = str(value).strip(" ")
    if isinstance(value, bool) or _RATE.fullmatch(text) is None:
        raise MoneyError(f"{text[:40]!r} is not an exchange rate such as 0.9123")
    rate = Decimal(text)
    if rate <= 0 or rate > 1_000_000:
        raise MoneyError("exchange rate must be a positive number")
    return format(rate, "f")


def convert(minor: int, currency: str, rate: Optional[str]) -> Optional[int]:
    """``minor`` of ``currency`` in base cents, or ``None`` when no rate is known."""
    if currency == BASE_CURRENCY:
        return minor
    if rate is None:
        return None
    base = Decimal(minor).scaleb(exponent(BASE_CURRENCY) - exponent(currency)) * Decimal(rate)
    return int(base.quantize(Decimal(1), rounding=ROUND_HALF_UP))


def split(total: int, weights: Sequence[int], *, counts: Optional[Sequence[int]] = None) -> List[int]:
    """Divide ``total`` in proportion to ``weights``; the parts add up to ``total`` exactly.

    All weights zero: equal parts. A negative total (a discount) is divided like its
    absolute value. With counts, each weight stands for that many consecutive equal
    parts. Return their sums without having to create one entry per copy.
    """
    if not weights:
        if total:
            raise MoneyError("nothing to divide the amount over")
        return []
    if any(w < 0 for w in weights):
        raise MoneyError("weights must not be negative")
    if counts is None:
        counts = [1] * len(weights)
    elif len(counts) != len(weights) or any(n < 1 for n in counts):
        raise MoneyError("each weight needs a positive count")
    weight_sum = sum(w * n for w, n in zip(weights, counts))
    if weight_sum == 0:
        weights, weight_sum = [1] * len(weights), sum(counts)
    sign, size = (-1, -total) if total < 0 else (1, total)
    parts, remainders = [], []
    for index, weight in enumerate(weights):
        quotient, remainder = divmod(size * weight, weight_sum)
        parts.append(quotient * counts[index])
        remainders.append((-remainder, index))
    left = size - sum(parts)
    for _, index in sorted(remainders):
        if not left:
            break
        extra = min(left, counts[index])
        parts[index] += extra
        left -= extra
    return [sign * part for part in parts]


def portion(total: int, count: int, start: int, stop: int) -> int:
    """What the copies ``start`` (inclusive) to ``stop`` (exclusive) of ``count`` equal copies cost."""
    quotient, remainder = divmod(total, count)
    return (stop - start) * quotient + min(stop, remainder) - min(start, remainder)
