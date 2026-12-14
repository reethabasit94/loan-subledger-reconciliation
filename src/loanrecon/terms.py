"""Contractual loan terms: what the agreement says, independent of what any system computed."""

from __future__ import annotations

import calendar
from dataclasses import dataclass
from datetime import date
from decimal import Decimal

from .daycount import CONVENTIONS
from .money import ZERO, D

BUCKETS = ("fees", "interest", "principal")
# waterfalls a regulator-reviewed servicing policy can have: interest is always satisfied before
# principal (otherwise interest would never be paid until payoff); only the position of fees moves
WATERFALLS = (("fees", "interest", "principal"), ("interest", "fees", "principal"), ("interest", "principal", "fees"))
ROUNDING = ("at_posting", "daily")


def add_months(d: date, n: int) -> date:
    y, m = divmod(d.month - 1 + n, 12)
    year, month = d.year + y, m + 1
    return date(year, month, min(d.day, calendar.monthrange(year, month)[1]))


@dataclass(frozen=True)
class LoanTerms:
    loan_id: str
    principal: Decimal
    annual_rate: Decimal                  # initial rate, e.g. Decimal("0.0899")
    term_months: int
    origination_date: date
    first_payment_date: date
    day_count: str = "30/360"
    waterfall: tuple[str, ...] = WATERFALLS[0]
    rounding: str = "at_posting"          # interest rounded when it is billed/paid, or every day
    margin: Decimal | None = None         # variable rate: index + margin, within floor/cap
    rate_floor: Decimal = ZERO
    rate_cap: Decimal | None = None
    recast_on_reset: bool = True          # re-amortise the payment when the rate resets

    def __post_init__(self) -> None:
        if self.day_count not in CONVENTIONS:
            raise ValueError(f"{self.loan_id}: day_count {self.day_count!r}")
        if tuple(self.waterfall) not in WATERFALLS:
            raise ValueError(f"{self.loan_id}: waterfall {self.waterfall!r} not an allowed policy")
        if self.rounding not in ROUNDING:
            raise ValueError(f"{self.loan_id}: rounding {self.rounding!r}")
        if self.principal <= 0 or self.term_months <= 0:
            raise ValueError(f"{self.loan_id}: principal and term must be positive")
        if self.first_payment_date <= self.origination_date:
            raise ValueError(f"{self.loan_id}: first payment must follow origination")

    @property
    def variable(self) -> bool:
        return self.margin is not None

    def clamp_rate(self, index_rate: Decimal) -> Decimal:
        r = max(D(index_rate) + (self.margin or ZERO), self.rate_floor)
        return min(r, self.rate_cap) if self.rate_cap is not None else r

    @classmethod
    def from_row(cls, row: dict) -> LoanTerms:
        opt = lambda k: D(row[k]) if row.get(k) not in (None, "") else None  # noqa: E731
        return cls(
            loan_id=str(row["loan_id"]), principal=D(row["principal"]), annual_rate=D(row["annual_rate"]),
            term_months=int(row["term_months"]), origination_date=_d(row["origination_date"]),
            first_payment_date=_d(row["first_payment_date"]), day_count=row.get("day_count") or "30/360",
            waterfall=tuple(str(row.get("waterfall") or "fees,interest,principal").split(",")),
            rounding=row.get("rounding") or "at_posting", margin=opt("margin"),
            rate_floor=opt("rate_floor") or ZERO, rate_cap=opt("rate_cap"),
            recast_on_reset=str(row.get("recast_on_reset", "true")).lower() in ("true", "1", "t"),
        )


def _d(x: object) -> date:
    return x if isinstance(x, date) else date.fromisoformat(str(x)[:10])
