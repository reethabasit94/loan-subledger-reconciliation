"""Sample servicer extracts for local development and tests: loans, events, and a servicer with defects.

Real loan-level servicing data is confidential, so ``simulate`` writes a small portfolio and
the daily extract files a servicing platform would deliver. The servicer's reported balances
are produced by the same engine, run with the platform's (mis)configuration for each loan:

* most loans: configured as the contract says, so they must reconcile to the cent;
* a share per defect: wrong day-count convention, waterfall with fees last, daily rounding,
  backdated events posted on the record date, and extracts cut before the day's last postings.

The GL gets the servicer's postings plus the occasional manual top-side journal without a loan id.
Because every defect is known, every break the recon produces has a known right answer.
"""

from __future__ import annotations

import csv
import json
import random
from dataclasses import dataclass
from datetime import date, timedelta
from decimal import Decimal
from pathlib import Path

from . import ledger as L
from .engine import Options, replay
from .events import Event
from .money import cents
from .terms import LoanTerms, add_months

DEFECTS = {
    "none": (Options(), 0),
    "day_count": (Options(day_count="ACT/360"), 0),
    "waterfall": (Options(waterfall=("interest", "principal", "fees")), 0),
    "rounding": (Options(rounding="daily"), 0),
    "backdating": (Options(backdating="post_on_record"), 0),
    "timing": (Options(), -1),
}
DEFECT_SHARE = {"day_count": 0.04, "waterfall": 0.03, "rounding": 0.04, "backdating": 0.05, "timing": 0.03}


@dataclass
class Portfolio:
    terms: list[LoanTerms]
    events: list[Event]
    defect: dict[str, str]


def portfolio(n_loans: int = 200, start: date = date(2025, 1, 1), seed: int = 7) -> Portfolio:
    rng = random.Random(seed)
    terms, events, defect = [], [], {}
    for i in range(n_loans):
        lid = f"L{i:06d}"
        orig = start + timedelta(days=rng.randrange(0, 60))
        variable = rng.random() < 0.2
        t = LoanTerms(loan_id=lid, principal=Decimal(rng.choice([5000, 12000, 25000, 40000, 150000])),
                      annual_rate=Decimal(rng.choice(["0.0699", "0.0899", "0.1249", "0.1799"])),
                      term_months=rng.choice([24, 36, 60, 120]), origination_date=orig,
                      first_payment_date=add_months(orig, 1), day_count=rng.choice(["30/360", "30/360", "ACT/365F"]),
                      margin=Decimal("0.0325") if variable else None, rate_floor=Decimal("0.04"),
                      rate_cap=Decimal("0.18") if variable else None)
        terms.append(t)
        r = rng.random()
        acc = 0.0
        defect[lid] = "none"
        for name, share in DEFECT_SHARE.items():
            acc += share
            if r < acc:
                defect[lid] = name
                break
        events += _loan_events(rng, t)
    return Portfolio(terms, events, defect)


def _loan_events(rng: random.Random, t: LoanTerms) -> list[Event]:
    lid, n = t.loan_id, 0
    out = [Event(lid, f"{lid}-D", "disbursement", t.origination_date, t.origination_date, t.principal)]
    pmt = replay(t, out, t.origination_date).state.installments[0].amount
    behaviour = rng.choices(["good", "late", "nsf", "default"], [0.8, 0.1, 0.07, 0.03])[0]
    for k in range(6):
        due = add_months(t.first_payment_date, k)
        n += 1
        if behaviour == "default" and k >= 2:
            if k == 5:
                out.append(Event(lid, f"{lid}-CO", "charge_off", due, due))
            continue
        paid_on = due + timedelta(days=rng.randrange(-3, 3) if behaviour != "late" else rng.randrange(16, 25))
        recorded = paid_on + timedelta(days=rng.choice([0, 0, 0, 1, 3]))      # lockbox and ACH lag: backdated
        if paid_on > due + timedelta(days=15):
            out.append(Event(lid, f"{lid}-LF{n}", "fee", due + timedelta(days=16), due + timedelta(days=16), Decimal("35.00"),
                             data={"fee_type": "late"}))
        amount = pmt + (Decimal(rng.choice([0, 0, 0, 100, 500])) if behaviour == "good" else 0)
        out.append(Event(lid, f"{lid}-P{n}", "payment", paid_on, recorded, amount))
        if behaviour == "nsf" and k == 2:
            back = recorded + timedelta(days=rng.randrange(3, 7))
            out.append(Event(lid, f"{lid}-R{n}", "reversal", back, back, ref=f"{lid}-P{n}"))
            out.append(Event(lid, f"{lid}-NSF{n}", "fee", back, back, Decimal("25.00"), data={"fee_type": "nsf"}))
    if t.variable:
        reset = add_months(t.first_payment_date, 3)
        out.append(Event(lid, f"{lid}-RR1", "rate_reset", reset, reset, data={"index_rate": rng.choice(["0.0433", "0.0512"])}))
    return out


def write_extracts(p: Portfolio, landing: Path, first: date, last: date, journal_every: int = 30) -> list[date]:
    """One folder per business day with what the platform would deliver that night."""
    days, d = [], first
    by_loan: dict[str, list[Event]] = {}
    for e in p.events:
        by_loan.setdefault(e.loan_id, []).append(e)
    while d <= last:
        folder = landing / d.isoformat()
        folder.mkdir(parents=True, exist_ok=True)
        if d == first:
            _csv(folder / "loan_terms.csv", [_terms_row(t) for t in p.terms])
        # the first delivery is the initial load: the full history recorded so far
        todays = [e for e in p.events if (e.recorded_at <= d if d == first else e.recorded_at == d)]
        _csv(folder / "events.csv", [_event_row(e) for e in todays],
             header=["loan_id", "event_id", "kind", "effective_date", "recorded_at", "amount", "ref", "data"])
        bal_rows, postings = [], []
        for t in p.terms:
            if t.origination_date > d:
                continue
            opt, shift = DEFECTS[p.defect[t.loan_id]]
            res = replay(t, by_loan.get(t.loan_id, []), d, known_at=d + timedelta(days=shift), options=opt)
            b = res.balances
            bal_rows.append({"loan_id": t.loan_id, "as_of": d, "principal": b.principal, "interest": b.interest, "fees": b.fees})
            postings += res.postings
        _csv(folder / "servicer_balances.csv", bal_rows, header=["loan_id", "as_of", "principal", "interest", "fees"])
        gl = L.balances(postings, d)
        journals = []
        if (d - first).days % journal_every == journal_every - 1:
            journals.append({"journal_id": f"JE-{d:%Y%m%d}", "account": L.INTEREST_RECEIVABLE, "as_of": d,
                             "amount": cents(Decimal("-12.40")), "loan_id": "", "memo": "top-side accrual true-up"})
        _csv(folder / "gl_journals.csv", journals, header=["journal_id", "account", "as_of", "amount", "loan_id", "memo"])
        topside = sum((Decimal(str(j["amount"])) for j in _all_journals(landing, d)), Decimal(0))
        rows = [{"account": a, "as_of": d, "balance": gl.get(a, Decimal(0)) + (topside if a == L.INTEREST_RECEIVABLE else 0)}
                for a in L.CONTROL]
        _csv(folder / "gl_balances.csv", rows)
        days.append(d)
        d += timedelta(days=1)
    (landing / "_truth.json").write_text(json.dumps(p.defect, indent=0))
    return days


def _all_journals(landing: Path, through: date) -> list[dict]:
    out = []
    for f in sorted(landing.glob("*/gl_journals.csv")):
        if date.fromisoformat(f.parent.name) <= through:
            with f.open() as fh:
                out += list(csv.DictReader(fh))
    return out


def _terms_row(t: LoanTerms) -> dict:
    return {"loan_id": t.loan_id, "product": "variable" if t.variable else "fixed", "principal": t.principal,
            "annual_rate": t.annual_rate, "term_months": t.term_months, "origination_date": t.origination_date,
            "first_payment_date": t.first_payment_date, "day_count": t.day_count, "waterfall": ",".join(t.waterfall),
            "rounding": t.rounding, "margin": t.margin or "", "rate_floor": t.rate_floor, "rate_cap": t.rate_cap or "",
            "recast_on_reset": t.recast_on_reset}


def _event_row(e: Event) -> dict:
    return {"loan_id": e.loan_id, "event_id": e.event_id, "kind": e.kind, "effective_date": e.effective_date,
            "recorded_at": e.recorded_at, "amount": e.amount, "ref": e.ref or "", "data": json.dumps(e.data) if e.data else ""}


def _csv(path: Path, rows: list[dict], header: list[str] | None = None) -> None:
    cols = header or (list(rows[0]) if rows else [])
    with path.open("w", newline="") as f:
        w = csv.DictWriter(f, fieldnames=cols)
        w.writeheader()
        w.writerows(rows)
