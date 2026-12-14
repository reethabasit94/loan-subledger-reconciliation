from datetime import date
from decimal import Decimal

from conftest import ev

from loanrecon import ledger as L
from loanrecon.engine import Options, replay
from loanrecon.recon import Reported, explain, reconcile_control, reconcile_loan

D = Decimal
AS_OF = date(2025, 3, 10)


def reported_from(terms, events, options=Options(), known_shift=0):
    from datetime import timedelta

    b = replay(terms, events, AS_OF, known_at=AS_OF + timedelta(days=known_shift), options=options).balances
    return Reported(terms.loan_id, AS_OF, b.principal, b.interest, b.fees)


def test_agreeing_servicer_has_no_breaks(terms, disbursed):
    expected = replay(terms, disbursed, AS_OF).balances
    assert reconcile_loan(terms, disbursed, reported_from(terms, disbursed), expected) == []


def test_day_count_defect_is_named(terms, disbursed):
    rep = reported_from(terms, disbursed, Options(day_count="ACT/360"))
    breaks = reconcile_loan(terms, disbursed, rep, replay(terms, disbursed, AS_OF).balances)
    assert {b.component for b in breaks} == {"interest"}
    assert {b.cause for b in breaks} == {"day_count:ACT/360"}


def test_waterfall_defect_is_named(terms, disbursed):
    evs = disbursed + [ev("fee", "F1", date(2025, 2, 1), amount="35"), ev("payment", "P1", date(2025, 2, 15), amount="200")]
    rep = reported_from(terms, evs, Options(waterfall=("interest", "principal", "fees")))
    assert explain(terms, evs, rep) == "waterfall:interest,principal,fees"


def test_backdating_and_timing_are_named(terms, disbursed):
    evs = disbursed + [ev("payment", "P1", date(2025, 2, 15), amount="500"), ev("reversal", "R1", date(2025, 2, 20), ref="P1")]
    assert explain(terms, evs, reported_from(terms, evs, Options(backdating="post_on_record"))) == "backdating"
    todays = disbursed + [ev("payment", "P2", AS_OF, amount="500")]
    assert explain(terms, todays, reported_from(terms, todays, known_shift=-1)) == "timing"


def test_unexplained_when_nothing_reproduces_it(terms, disbursed):
    exp = replay(terms, disbursed, AS_OF).balances
    rep = Reported("L1", AS_OF, exp.principal - D("250.00"), exp.interest, exp.fees)
    assert {b.cause for b in reconcile_loan(terms, disbursed, rep, exp)} == {"unexplained"}


def test_missing_in_servicer(terms, disbursed):
    breaks = reconcile_loan(terms, disbursed, None, replay(terms, disbursed, AS_OF).balances)
    assert {b.cause for b in breaks} == {"missing_in_servicer"}


def test_control_break_explained_by_topside_journal():
    rep = [Reported("A", AS_OF, D("100.00"), D("5.00"), D("0")), Reported("B", AS_OF, D("50.00"), D("2.50"), D("35.00"))]
    gl = {L.LOANS: D("150.00"), L.INTEREST_RECEIVABLE: D("-4.90"), L.FEES_RECEIVABLE: D("35.00")}
    journals = [{"journal_id": "JE1", "account": L.INTEREST_RECEIVABLE, "as_of": "2025-03-01", "amount": "-12.40", "loan_id": ""}]
    out = reconcile_control(AS_OF, rep, gl, journals)
    assert [(c.account, c.cause, c.journals) for c in out] == [(L.INTEREST_RECEIVABLE, "unallocated_journal", ("JE1",))]
