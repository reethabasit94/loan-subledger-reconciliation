"""Replay a loan from its terms and events to the balances it *should* have on any date.

The servicer's subledger is a stored balance that every system touch has mutated. This engine
never stores a balance: it derives principal, interest receivable, fees, delinquency and the GL
postings from the contract and the event history, so an expected balance can be rebuilt for any
(effective date, known-at date) pair and compared with what the servicer reports.

Interest accrues in segments between events (``P * r * year_fraction(a, b)``), which is exact for
every day-count convention, including 30/360 month ends. Accrued interest is kept as an exact
fraction (``money.F``) and is
rounded when it is posted or paid (``at_posting``), or rounded every day (``daily``); both are real
platform behaviours and they drift apart by cents a month.

Balances are "close of business": a snapshot on day d includes events effective on d and interest
for day d.
"""

from __future__ import annotations

import json
from dataclasses import asdict, dataclass, field, replace
from datetime import date, timedelta
from decimal import Decimal
from fractions import Fraction

from . import ledger as L
from .daycount import year_fraction
from .events import Event, effective_events
from .money import ZERO, D, F, cents
from .schedule import Installment, build_schedule, days_past_due
from .terms import LoanTerms, add_months
from .waterfall import allocate

ONE_DAY = timedelta(days=1)


@dataclass(frozen=True)
class Options:
    """Overrides used to replay a loan the way a (mis)configured platform would."""

    day_count: str | None = None
    waterfall: tuple[str, ...] | None = None
    rounding: str | None = None
    backdating: str = "reapply"

    def resolve(self, terms: LoanTerms) -> LoanTerms:
        return replace(terms, day_count=self.day_count or terms.day_count,
                       waterfall=tuple(self.waterfall or terms.waterfall), rounding=self.rounding or terms.rounding)


@dataclass(frozen=True)
class Balances:
    as_of: date
    principal: Decimal
    interest: Decimal
    fees: Decimal
    suspense: Decimal
    dpd: int
    status: str

    def component(self, name: str) -> Decimal:
        return getattr(self, name)


@dataclass(frozen=True)
class Allocation:
    loan_id: str
    payment_id: str
    effective_date: date
    amount: Decimal
    fees: Decimal
    interest: Decimal
    principal: Decimal
    unapplied: Decimal
    recovery: Decimal = ZERO


@dataclass
class LoanState:
    loan_id: str
    as_of: date                       # interest has accrued up to (not including) this date
    rate: Decimal
    principal: Decimal = ZERO
    interest_accrued: Fraction = Fraction(0)  # exact, unrounded under at_posting
    fees: Decimal = ZERO
    suspense: Decimal = ZERO
    charged_off_principal: Decimal = ZERO
    paid_toward_schedule: Decimal = ZERO
    status: str = "pending"           # pending -> active -> paid_off | charged_off
    installments: list[Installment] = field(default_factory=list)
    applied: int = 0

    def balances(self, on: date) -> Balances:
        return Balances(as_of=on, principal=self.principal, interest=cents(self.interest_accrued), fees=self.fees,
                        suspense=self.suspense, dpd=days_past_due(self.installments, self.paid_toward_schedule, on)
                        if self.status == "active" else 0, status=self.status)

    def to_json(self) -> str:
        d = asdict(self)
        return json.dumps(d, default=str)

    @classmethod
    def from_json(cls, s: str) -> LoanState:
        d = json.loads(s)
        d["installments"] = [Installment(int(i["number"]), date.fromisoformat(i["due_date"]), D(i["amount"])) for i in d["installments"]]
        for k in ("rate", "principal", "fees", "suspense", "charged_off_principal", "paid_toward_schedule"):
            d[k] = D(d[k])
        d["interest_accrued"] = Fraction(d["interest_accrued"])
        d["as_of"] = date.fromisoformat(d["as_of"])
        return cls(**d)


@dataclass
class Result:
    state: LoanState
    balances: Balances
    postings: list[L.Posting]
    allocations: list[Allocation]
    snapshots: dict[date, Balances]


class Engine:
    def __init__(self, terms: LoanTerms, options: Options = Options()):
        self.terms = options.resolve(terms)
        self.options = options
        self.postings: list[L.Posting] = []
        self.allocations: list[Allocation] = []
        self._by_payment: dict[str, Allocation] = {}

    def start(self) -> LoanState:
        t = self.terms
        return LoanState(loan_id=t.loan_id, as_of=t.origination_date, rate=t.annual_rate,
                         installments=build_schedule(t.principal, t.annual_rate, t.term_months, t.first_payment_date))

    # -- accrual -----------------------------------------------------------------------------
    def accrue(self, s: LoanState, to: date) -> None:
        if to <= s.as_of:
            return
        if s.status == "active" and s.principal > 0 and s.rate > 0:
            before = cents(s.interest_accrued)
            dc = self.terms.day_count
            if self.terms.rounding == "daily":
                d = s.as_of
                while d < to:
                    s.interest_accrued += F(cents(F(s.principal) * F(s.rate) * year_fraction(d, d + ONE_DAY, dc)))
                    d += ONE_DAY
            else:
                s.interest_accrued += F(s.principal) * F(s.rate) * year_fraction(s.as_of, to, dc)
            delta = cents(s.interest_accrued) - before
            if delta:
                self._post(s, f"accrual:{to - ONE_DAY}", to - ONE_DAY, (L.INTEREST_RECEIVABLE, delta), (L.INTEREST_INCOME, -delta))
        s.as_of = to

    # -- events ------------------------------------------------------------------------------
    def apply(self, s: LoanState, e: Event) -> None:
        if e.loan_id != s.loan_id:
            raise ValueError(f"event {e.event_id} belongs to {e.loan_id}, not {s.loan_id}")
        self.accrue(s, e.effective_date)
        handler = getattr(self, f"_on_{e.kind}")
        handler(s, e)
        s.applied += 1

    def _on_disbursement(self, s: LoanState, e: Event) -> None:
        s.principal += e.amount
        s.status = "active"
        self._post(s, e.event_id, e.effective_date, (L.LOANS, e.amount), (L.CASH, -e.amount))

    def _on_payment(self, s: LoanState, e: Event) -> None:
        if s.status == "charged_off":
            a = Allocation(s.loan_id, e.event_id, e.effective_date, e.amount, ZERO, ZERO, ZERO, ZERO, recovery=e.amount)
            self._post(s, e.event_id, e.effective_date, (L.CASH, e.amount), (L.RECOVERIES, -e.amount))
        else:
            due = {"fees": s.fees, "interest": cents(s.interest_accrued), "principal": s.principal}
            alloc, left = allocate(e.amount, due, self.terms.waterfall)
            s.fees -= alloc["fees"]
            s.interest_accrued -= F(alloc["interest"])
            s.principal -= alloc["principal"]
            s.suspense += left
            s.paid_toward_schedule += alloc["interest"] + alloc["principal"]
            a = Allocation(s.loan_id, e.event_id, e.effective_date, e.amount, alloc["fees"], alloc["interest"], alloc["principal"], left)
            self._post(s, e.event_id, e.effective_date, (L.CASH, e.amount), (L.FEES_RECEIVABLE, -a.fees),
                       (L.INTEREST_RECEIVABLE, -a.interest), (L.LOANS, -a.principal), (L.SUSPENSE, -left))
            self._settle(s)
        self.allocations.append(a)
        self._by_payment[e.event_id] = a

    def _on_reversal(self, s: LoanState, e: Event) -> None:
        """Only reached under ``post_on_record``: undo the allocation on the reversal date, no recompute."""
        a = self._by_payment.get(e.ref or "")
        if a is None:
            return  # reversal of a payment this replay never saw (outside the window)
        if a.recovery:
            self._post(s, e.event_id, e.effective_date, (L.RECOVERIES, a.recovery), (L.CASH, -a.recovery))
        else:
            if s.status == "paid_off":
                s.status = "active"
            s.fees += a.fees
            s.interest_accrued += F(a.interest)
            s.principal += a.principal
            s.suspense -= a.unapplied
            s.paid_toward_schedule -= a.interest + a.principal
            self._post(s, e.event_id, e.effective_date, (L.FEES_RECEIVABLE, a.fees), (L.INTEREST_RECEIVABLE, a.interest),
                       (L.LOANS, a.principal), (L.SUSPENSE, a.unapplied), (L.CASH, -a.amount))

    def _on_fee(self, s: LoanState, e: Event) -> None:
        if s.status != "active":
            return
        s.fees += e.amount
        self._post(s, e.event_id, e.effective_date, (L.FEES_RECEIVABLE, e.amount), (L.FEE_INCOME, -e.amount))

    def _on_waiver(self, s: LoanState, e: Event) -> None:
        bucket = e.data.get("bucket", "fees")
        if bucket == "fees":
            amt = min(e.amount, s.fees)
            s.fees -= amt
            self._post(s, e.event_id, e.effective_date, (L.FEE_INCOME, amt), (L.FEES_RECEIVABLE, -amt))
        elif bucket == "interest":
            amt = min(e.amount, cents(s.interest_accrued))
            s.interest_accrued -= F(amt)
            self._post(s, e.event_id, e.effective_date, (L.INTEREST_INCOME, amt), (L.INTEREST_RECEIVABLE, -amt))
        else:
            raise ValueError(f"{e.event_id}: waiver bucket {bucket!r}")
        self._settle(s)

    def _on_rate_reset(self, s: LoanState, e: Event) -> None:
        if not self.terms.variable:
            raise ValueError(f"{e.event_id}: rate reset on fixed-rate loan {s.loan_id}")
        s.rate = self.terms.clamp_rate(D(e.data["index_rate"]))
        if self.terms.recast_on_reset:
            self._recast(s, e.effective_date)

    def _on_modification(self, s: LoanState, e: Event) -> None:
        if e.data.get("capitalize_interest"):
            cap = cents(s.interest_accrued)
            s.interest_accrued -= F(cap)
            s.principal += cap
            self._post(s, e.event_id, e.effective_date, (L.LOANS, cap), (L.INTEREST_RECEIVABLE, -cap))
        if "new_rate" in e.data:
            s.rate = D(e.data["new_rate"])
        self._recast(s, e.effective_date, term=e.data.get("new_term_months"))

    def _on_charge_off(self, s: LoanState, e: Event) -> None:
        if s.status != "active":
            return
        p, i, f = s.principal, cents(s.interest_accrued), s.fees
        self._post(s, e.event_id, e.effective_date, (L.ALLOWANCE, p), (L.LOANS, -p), (L.INTEREST_INCOME, i),
                   (L.INTEREST_RECEIVABLE, -i), (L.FEE_INCOME, f), (L.FEES_RECEIVABLE, -f))
        s.charged_off_principal, s.principal, s.interest_accrued, s.fees = p, ZERO, Fraction(0), ZERO
        s.status = "charged_off"

    # -- helpers -----------------------------------------------------------------------------
    def _recast(self, s: LoanState, on: date, term: int | None = None) -> None:
        past = [i for i in s.installments if i.due_date <= on]
        future = [i for i in s.installments if i.due_date > on]
        n = int(term) if term else len(future)
        if n <= 0 or s.principal <= 0:
            return
        first_due = future[0].due_date if future else add_months(past[-1].due_date if past else on, 1)
        s.installments = past + build_schedule(s.principal, s.rate, n, first_due, start_number=len(past) + 1)

    def _settle(self, s: LoanState) -> None:
        if s.status == "active" and s.principal == 0 and cents(s.interest_accrued) == 0 and s.fees == 0:
            s.status = "paid_off"

    def _post(self, s: LoanState, event_id: str, on: date, *lines: tuple[str, Decimal]) -> None:
        for account, amount in lines:
            if amount:
                self.postings.append(L.Posting(s.loan_id, event_id, on, account, amount))


def needs_full_replay(new_events: list[Event], balance_date: date) -> bool:
    """A checkpoint at ``balance_date`` can absorb events effective after it, nothing else."""
    return any(e.kind == "reversal" or e.effective_date <= balance_date for e in new_events)


def replay(terms: LoanTerms, events: list[Event], as_of: date, *, known_at: date | None = None, options: Options = Options(),
           snapshots: tuple[date, ...] | list[date] = (), start: LoanState | None = None) -> Result:
    """Balances at close of ``as_of`` from the events known on ``known_at`` (default: ``as_of``).

    ``start`` resumes from a checkpoint: only events effective on or after the checkpoint date are
    applied, so the caller must fall back to a full replay when a backdated event arrives (see
    ``pipeline.needs_full_replay``).
    """
    eng = Engine(terms, options)
    state = start if start is not None else eng.start()
    pending = sorted(d for d in snapshots if d <= as_of)
    out: dict[date, Balances] = {}
    for e in effective_events(events, known_at or as_of, options.backdating):
        if e.effective_date > as_of:
            break
        if start is not None and e.effective_date < start.as_of:
            continue
        while pending and pending[0] < e.effective_date:
            d = pending.pop(0)
            eng.accrue(state, d + ONE_DAY)
            out[d] = state.balances(d)
        eng.apply(state, e)
    for d in pending:
        eng.accrue(state, d + ONE_DAY)
        out[d] = state.balances(d)
    eng.accrue(state, as_of + ONE_DAY)
    return Result(state=state, balances=state.balances(as_of), postings=eng.postings, allocations=eng.allocations, snapshots=out)
