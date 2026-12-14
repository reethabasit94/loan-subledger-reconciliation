"""Day-count conventions: the year fraction interest accrues over between two dates.

Picking the wrong one is the most common silent accrual defect between a loan agreement and a
servicing platform: ACT/360 vs 30/360 on a 10% loan of $250k is ~$7 of interest in a 31-day month.

* ``ACT/360``  actual days / 360 (most commercial and many consumer loans)
* ``ACT/365F`` actual days / 365, leap years included
* ``30/360``   30/360 US bond basis (ISDA 2006 4.16(f)): D1=31 -> 30; D2=31 -> 30 only if D1 is 30 or 31
* ``30E/360``  Eurobond basis (ISDA 2006 4.16(g)): any 31st -> 30
"""

from __future__ import annotations

from datetime import date
from fractions import Fraction

CONVENTIONS = ("ACT/360", "ACT/365F", "30/360", "30E/360")


def day_count(start: date, end: date, convention: str) -> int:
    if convention in ("ACT/360", "ACT/365F"):
        return (end - start).days
    d1, d2 = start.day, end.day
    if convention == "30/360":
        if d1 == 31:
            d1 = 30
        if d2 == 31 and d1 == 30:
            d2 = 30
    elif convention == "30E/360":
        d1, d2 = min(d1, 30), min(d2, 30)
    else:
        raise ValueError(f"unknown day-count convention {convention!r}; one of {CONVENTIONS}")
    return 360 * (end.year - start.year) + 30 * (end.month - start.month) + (d2 - d1)


def basis(convention: str) -> int:
    return 365 if convention == "ACT/365F" else 360


def year_fraction(start: date, end: date, convention: str) -> Fraction:
    """Exact: days / basis as a Fraction."""
    if end < start:
        raise ValueError("end before start")
    return Fraction(day_count(start, end, convention), basis(convention))
