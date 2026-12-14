"""Three-way reconciliation: contract replay vs servicer subledger vs general ledger.

1. **Loan level**: the balance the contract and events imply (``engine.replay``) against the
   balance the servicer reports, per component (principal, interest, fees).
2. **Control level**: the sum of the servicer's loan balances against the GL control accounts.

A break is only useful if it says *why*. Most loan-level breaks come from a handful of known
platform behaviours, and each one can be replayed: if replaying the loan under a defect reproduces
the servicer's numbers to the cent, the defect is the explanation. Candidates, in order:

* ``timing``                   the servicer's extract did not yet include events recorded on the day
* ``backdating``               backdated events posted on the record date without recomputing interest
* ``day_count:<convention>``   interest accrued under another day-count convention
* ``waterfall:<order>``        payments allocated in another order
* ``rounding:<policy>``        interest rounded daily instead of at posting (or the reverse)
* ``unexplained``              nothing reproduces it: a person has to look

Classification never changes a number. It routes the break: a convention or waterfall defect is a
platform configuration ticket for every loan on that product; ``unexplained`` goes to an analyst.
"""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Iterable
from dataclasses import dataclass
from datetime import date, timedelta
from decimal import Decimal

from . import ledger as L
from .daycount import CONVENTIONS
from .engine import Balances, Options, replay
from .events import Event
from .money import CENT, ZERO
from .terms import ROUNDING, WATERFALLS, LoanTerms

COMPONENTS = ("principal", "interest", "fees")


@dataclass(frozen=True)
class Reported:
    """A servicer subledger row: what the platform says the loan's balances are."""

    loan_id: str
    as_of: date
    principal: Decimal
    interest: Decimal
    fees: Decimal

    def component(self, name: str) -> Decimal:
        return getattr(self, name)


@dataclass(frozen=True)
class Break:
    loan_id: str
    as_of: date
    component: str
    expected: Decimal
    reported: Decimal
    diff: Decimal               # reported - expected
    cause: str
    detail: str = ""


@dataclass(frozen=True)
class ControlBreak:
    as_of: date
    account: str
    subledger_total: Decimal
    gl_balance: Decimal
    diff: Decimal               # gl - subledger
    cause: str
    journals: tuple[str, ...] = ()


def _matches(b: Balances, r: Reported, tol: Decimal) -> bool:
    return all(abs(r.component(c) - b.component(c)) <= tol for c in COMPONENTS)


def candidates(terms: LoanTerms) -> list[tuple[str, Options, int]]:
    """(cause, options, known_at shift in days) to try, most common first."""
    out: list[tuple[str, Options, int]] = [("timing", Options(), -1), ("backdating", Options(backdating="post_on_record"), 0)]
    out += [(f"day_count:{c}", Options(day_count=c), 0) for c in CONVENTIONS if c != terms.day_count]
    out += [(f"waterfall:{','.join(w)}", Options(waterfall=w), 0) for w in WATERFALLS if w != tuple(terms.waterfall)]
    out += [(f"rounding:{r}", Options(rounding=r), 0) for r in ROUNDING if r != terms.rounding]
    return out


def explain(terms: LoanTerms, events: list[Event], reported: Reported, tol: Decimal = CENT) -> str:
    for cause, opt, shift in candidates(terms):
        b = replay(terms, events, reported.as_of, known_at=reported.as_of + timedelta(days=shift), options=opt).balances
        if _matches(b, reported, tol):
            return cause
    return "unexplained"


def reconcile_loan(terms: LoanTerms, events: list[Event], reported: Reported | None, expected: Balances,
                   tol: Decimal = CENT) -> list[Break]:
    """Breaks for one loan on one date; empty when the servicer agrees with the contract."""
    if reported is None:
        if expected.status in ("paid_off", "charged_off") and all(expected.component(c) == 0 for c in COMPONENTS):
            return []
        return [Break(terms.loan_id, expected.as_of, c, expected.component(c), ZERO, -expected.component(c), "missing_in_servicer")
                for c in COMPONENTS if expected.component(c) != 0]
    diffs = {c: reported.component(c) - expected.component(c) for c in COMPONENTS}
    off = {c: d for c, d in diffs.items() if abs(d) > tol}
    if not off:
        return []
    cause = explain(terms, events, reported, tol)
    return [Break(terms.loan_id, reported.as_of, c, expected.component(c), reported.component(c), d, cause) for c, d in off.items()]


def orphans(reported: Iterable[Reported], known_loans: set[str]) -> list[Break]:
    """Servicer balances for loans the contract system has never heard of."""
    return [Break(r.loan_id, r.as_of, c, ZERO, r.component(c), r.component(c), "missing_in_contracts")
            for r in reported if r.loan_id not in known_loans for c in COMPONENTS if r.component(c) != 0]


def reconcile_control(as_of: date, reported: Iterable[Reported], gl: dict[str, Decimal],
                      journals: Iterable[dict] = (), tol: Decimal = CENT) -> list[ControlBreak]:
    """Servicer subledger totals vs GL control accounts.

    A difference that equals the sum of manual journals on that account without a loan id (top-side
    adjustments) is ``unallocated_journal``: the GL is right in total and the subledger cannot say
    which loans it belongs to.
    """
    totals: dict[str, Decimal] = defaultdict(lambda: ZERO)
    for r in reported:
        for account, comp in L.CONTROL.items():
            totals[account] += r.component(comp)
    manual: dict[str, list[dict]] = defaultdict(list)
    for j in journals:
        if not j.get("loan_id") and date.fromisoformat(str(j["as_of"])[:10]) <= as_of:
            manual[j["account"]].append(j)
    out = []
    for account in L.CONTROL:
        g, s = gl.get(account, ZERO), totals[account]
        diff = g - s
        if abs(diff) <= tol:
            continue
        js = manual.get(account, [])
        jsum = sum((Decimal(str(j["amount"])) for j in js), ZERO)
        cause = "unallocated_journal" if js and abs(diff - jsum) <= tol else "unexplained"
        out.append(ControlBreak(as_of, account, s, g, diff, cause, tuple(str(j["journal_id"]) for j in js) if cause != "unexplained" else ()))
    return out


def summarise(breaks: Iterable[Break]) -> dict[str, dict[str, object]]:
    """Per cause: loans affected and absolute amount, for the daily recon report."""
    loans: dict[str, set[str]] = defaultdict(set)
    amount: dict[str, Decimal] = defaultdict(lambda: ZERO)
    for b in breaks:
        loans[b.cause].add(b.loan_id)
        amount[b.cause] += abs(b.diff)
    return {c: {"loans": len(loans[c]), "abs_amount": str(amount[c])} for c in sorted(loans)}

