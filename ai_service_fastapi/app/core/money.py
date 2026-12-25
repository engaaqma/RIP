"""Exact Decimal monetary arithmetic and Half-Up rounding (ARC-20)."""

from __future__ import annotations

from decimal import ROUND_HALF_UP, Decimal, InvalidOperation

MONEY_QUANT = Decimal("0.01")


def to_money(value: Decimal | int | str) -> Decimal:
    """Convert an exact numeric value to Decimal(14,2) with ROUND_HALF_UP.

    Floats are explicitly rejected to enforce ARC-20.
    """
    if isinstance(value, float):
        raise TypeError("float is forbidden for monetary calculations (ARC-20)")
    try:
        dec = value if isinstance(value, Decimal) else Decimal(str(value))
    except InvalidOperation as exc:
        raise ValueError(f"Invalid monetary value: {value!r}") from exc
    if not dec.is_finite():
        raise ValueError("Monetary value must be finite")
    return dec.quantize(MONEY_QUANT, rounding=ROUND_HALF_UP)
