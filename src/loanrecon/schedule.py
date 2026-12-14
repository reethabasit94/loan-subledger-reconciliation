"""Level-payment amortisation: the installments a borrower owes, used for delinquency (days past due)."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date
from decimal import Decimal

from .money import ZERO, cents
from .terms import add_months


@dataclass(frozen=True)
class Installment:
    number: int
    due_date: date
    amount: Decimal


def level_payment(principal: Decimal, annual_rate: Decimal, n: int) -> Decimal:
    """Monthly payment that amortises ``principal`` over ``n`` months at ``annual_rate`` / 12."""
    if n <= 0:
        raise ValueError("n must be positive")
    r = annual_rate / 12
    if r == 0:
        return cents(principal / n)
    return cents(principal * r / (1 - (1 + r) ** -n))


def build_schedule(principal: Decimal, annual_rate: Decimal, n: int, first_due: date, start_number: int = 1) -> list[Installment]:
    if principal <= ZERO:
        return []
    pmt = level_payment(principal, annual_rate, n)
    return [Installment(start_number + k, add_months(first_due, k), pmt) for k in range(n)]


def days_past_due(installments: list[Installment], paid: Decimal, on: date) -> int:
    """Days since the oldest installment not covered by cumulative payments (0 if current)."""
    due = ZERO
    for inst in installments:
        if inst.due_date > on:
            break
        due += inst.amount
        if due > paid:
            return (on - inst.due_date).days
    return 0
