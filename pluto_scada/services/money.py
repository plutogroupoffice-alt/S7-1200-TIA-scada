"""Exact money arithmetic for invoices, journals and tax.

SQLite stores floats, so the only way to keep a ledger exact is to never accumulate raw float
error: every monetary value is quantized to a cent with half-up rounding *on Decimal*, and every
sum is performed on Decimal before being stored back as a 2-decimal float.

    money(2.675)                 -> 2.68   (round(2.675, 2) in float is 2.67)
    mul(33.333, 19.99)           -> 666.33
    vat_on(940.0, 14)           -> 131.60
"""

from __future__ import annotations

from decimal import Decimal, InvalidOperation, ROUND_HALF_UP
from typing import Iterable

CENT = Decimal("0.01")
ZERO = Decimal("0.00")


def dec(value) -> Decimal:
    """Convert any numeric input to an exact Decimal (never via binary float artefacts)."""
    if isinstance(value, Decimal):
        return value
    if value is None:
        return ZERO
    try:
        return Decimal(str(value))
    except (InvalidOperation, ValueError, TypeError):
        return ZERO


def money(value) -> float:
    """Quantize to a cent, half-up, and return the storable float."""
    return float(dec(value).quantize(CENT, rounding=ROUND_HALF_UP))


def mul(*factors) -> float:
    """Multiply weights/prices exactly, then round once at the end."""
    total = Decimal("1")
    for f in factors:
        total *= dec(f)
    return float(total.quantize(CENT, rounding=ROUND_HALF_UP))


def sub(a, b) -> float:
    return float((dec(a) - dec(b)).quantize(CENT, rounding=ROUND_HALF_UP))


def total(values: Iterable) -> float:
    acc = ZERO
    for v in values:
        acc += dec(v)
    return float(acc.quantize(CENT, rounding=ROUND_HALF_UP))


def rate(value, percent) -> float:
    """VAT (or any percentage) on a net amount."""
    return float((dec(value) * dec(percent) / Decimal("100")).quantize(CENT, rounding=ROUND_HALF_UP))


def vat_split(gross, percent) -> tuple[float, float]:
    """Split a tax-inclusive amount into (net, tax). Used for credit notes."""
    g = dec(gross)
    p = dec(percent)
    if p <= 0:
        return float(g.quantize(CENT, rounding=ROUND_HALF_UP)), 0.0
    net = (g / (Decimal("1") + p / Decimal("100"))).quantize(CENT, rounding=ROUND_HALF_UP)
    return float(net), float((g - net).quantize(CENT, rounding=ROUND_HALF_UP))


def balanced(debits: Iterable, credits: Iterable, tolerance: float = 0.0) -> bool:
    """Exact comparison of a journal's two sides (tolerance only if explicitly allowed)."""
    d = dec(total(debits))
    c = dec(total(credits))
    return abs(d - c) <= dec(tolerance)
