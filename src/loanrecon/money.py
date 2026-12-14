"""Money is Decimal end to end. Floats never touch a balance.

``cents`` rounds half *toward +infinity* (floor(x * 100 + 0.5) / 100), not ``ROUND_HALF_UP``.
Python's ``ROUND_HALF_UP`` rounds ties away from zero, which is not translation invariant: after a
payment of 100.01 against accrued interest of 100.005, the residual -0.005 rounds to -0.01, the
receivable drops a cent below what the GL posted, and the subledger no longer ties to the control
account. With half-toward-+infinity, ``cents(x - c) == cents(x) - c`` for any whole-cent ``c``.

Unrounded accrued interest is a ``Fraction`` (see ``F``) so that accruing in many segments (resumed
from checkpoints) and in one segment (full replay) give the same number, not just nearly the same.
"""

from __future__ import annotations

from decimal import ROUND_FLOOR, Decimal, getcontext
from fractions import Fraction

getcontext().prec = 34

ZERO = Decimal("0")
CENT = Decimal("0.01")
_HALF = Decimal("0.5")
_HUNDRED = Decimal(100)


def D(x: object) -> Decimal:
    """Exact Decimal from int/str/Decimal; floats go through repr so 0.1 stays 0.1."""
    if isinstance(x, Decimal):
        return x
    if x is None or x == "":
        return ZERO
    return Decimal(str(x))


def cents(x: object) -> Decimal:
    if isinstance(x, Fraction):
        x = Decimal(x.numerator) / Decimal(x.denominator)   # exact whenever x is a tie (a terminating decimal)
    return ((D(x) * _HUNDRED + _HALF).to_integral_value(rounding=ROUND_FLOOR) / _HUNDRED).quantize(CENT)


def F(x: object) -> Fraction:
    """Exact rational. Accrued interest is kept as a Fraction: Decimal division is not associative
    (12000 * 0.12 * 9/360 accrued in two pieces vs one can land either side of a half cent)."""
    return x if isinstance(x, Fraction) else Fraction(D(x))
