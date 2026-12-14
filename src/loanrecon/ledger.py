"""Chart of accounts and double-entry postings. Signed amounts: debit positive, credit negative.

Every event's postings sum to zero (``assert_balanced``); a subledger whose postings do not balance
cannot be reconciled to anything.
"""

from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass
from datetime import date
from decimal import Decimal

from .money import ZERO

CASH = "1000-cash-clearing"
LOANS = "1200-loans-receivable"
INTEREST_RECEIVABLE = "1210-interest-receivable"
FEES_RECEIVABLE = "1220-fees-receivable"
ALLOWANCE = "1290-allowance-for-credit-losses"
SUSPENSE = "2100-unapplied-cash"
INTEREST_INCOME = "4000-interest-income"
FEE_INCOME = "4100-fee-income"
RECOVERIES = "4900-recoveries"

# control accounts: the GL balance must equal the sum of the loan-level subledger
CONTROL = {LOANS: "principal", INTEREST_RECEIVABLE: "interest", FEES_RECEIVABLE: "fees"}


@dataclass(frozen=True)
class Posting:
    loan_id: str
    event_id: str
    posted_on: date
    account: str
    amount: Decimal


def assert_balanced(postings: list[Posting]) -> None:
    by_event: dict[tuple[str, str], Decimal] = defaultdict(lambda: ZERO)
    for p in postings:
        by_event[(p.loan_id, p.event_id)] += p.amount
    bad = {k: v for k, v in by_event.items() if v != 0}
    if bad:
        raise AssertionError(f"unbalanced postings: {bad}")


def balances(postings: list[Posting], on: date) -> dict[str, Decimal]:
    out: dict[str, Decimal] = defaultdict(lambda: ZERO)
    for p in postings:
        if p.posted_on <= on:
            out[p.account] += p.amount
    return dict(out)
