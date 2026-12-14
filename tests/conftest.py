from datetime import date
from decimal import Decimal

import pytest

from loanrecon.events import Event
from loanrecon.terms import LoanTerms


@pytest.fixture
def terms() -> LoanTerms:
    return LoanTerms(loan_id="L1", principal=Decimal("12000"), annual_rate=Decimal("0.12"), term_months=12,
                     origination_date=date(2025, 1, 15), first_payment_date=date(2025, 2, 15), day_count="30/360")


def ev(kind: str, eid: str, eff: date, rec: date | None = None, amount: str = "0", ref: str | None = None, **data) -> Event:
    return Event("L1", eid, kind, eff, rec or eff, Decimal(amount), ref=ref, data=data)


@pytest.fixture
def disbursed() -> list[Event]:
    return [ev("disbursement", "D", date(2025, 1, 15), amount="12000")]
