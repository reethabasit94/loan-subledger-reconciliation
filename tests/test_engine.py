from dataclasses import replace
from datetime import date
from decimal import Decimal

from conftest import ev

from loanrecon import ledger as L
from loanrecon.engine import LoanState, Options, needs_full_replay, replay
from loanrecon.schedule import days_past_due, level_payment

D = Decimal


def test_level_payment():
    assert level_payment(D("10000"), D("0.12"), 12) == D("888.49")
    assert level_payment(D("1200"), D("0"), 12) == D("100.00")


def test_accrual_by_convention(terms, disbursed):
    # close of business Feb 14 = interest through Feb 14: 30 days under 30/360, 31 actual days
    assert replay(terms, disbursed, date(2025, 2, 14)).balances.interest == D("120.00")
    assert replay(terms, disbursed, date(2025, 2, 14), options=Options(day_count="ACT/360")).balances.interest == D("124.00")


def test_payment_waterfall_and_next_day_interest(terms, disbursed):
    evs = disbursed + [ev("payment", "P1", date(2025, 2, 15), amount="500")]
    res = replay(terms, evs, date(2025, 2, 15))
    a = res.allocations[0]
    assert (a.fees, a.interest, a.principal, a.unapplied) == (D(0), D("120.00"), D("380.00"), D(0))
    assert res.balances.principal == D("11620.00")
    assert res.balances.interest == D("3.87")          # 11,620 x 12% / 360 for Feb 15


def test_reversal_reapply_charges_interest_the_shortcut_never_does(terms, disbursed):
    evs = disbursed + [ev("payment", "P1", date(2025, 2, 15), amount="500"),
                       ev("reversal", "R1", date(2025, 2, 20), ref="P1")]
    right = replay(terms, evs, date(2025, 2, 20)).balances
    shortcut = replay(terms, evs, date(2025, 2, 20), options=Options(backdating="post_on_record")).balances
    assert right.principal == shortcut.principal == D("12000")
    assert right.interest == D("144.00")                # 36 days of 30/360 on 12,000: as if never paid
    assert shortcut.interest == D("143.37")             # misses 5 days of interest on the 380 put back
    # before the reversal was known, both agree the payment happened
    before = replay(terms, evs, date(2025, 2, 20), known_at=date(2025, 2, 19)).balances
    assert before.principal == D("11620.00")


def test_backdated_payment_recomputes_interest(terms, disbursed):
    late_posted = disbursed + [ev("payment", "P1", date(2025, 2, 15), date(2025, 2, 18), amount="500")]
    on_time = disbursed + [ev("payment", "P1", date(2025, 2, 15), amount="500")]
    assert replay(terms, late_posted, date(2025, 2, 20)).balances == replay(terms, on_time, date(2025, 2, 20)).balances
    shortcut = replay(terms, late_posted, date(2025, 2, 20), options=Options(backdating="post_on_record")).balances
    assert shortcut.interest != replay(terms, on_time, date(2025, 2, 20)).balances.interest


def test_daily_rounding_drifts_from_rounding_at_posting():
    from loanrecon.terms import LoanTerms

    t = LoanTerms("L2", D("12345"), D("0.0799"), 36, date(2025, 1, 1), date(2025, 2, 1), day_count="ACT/365F")
    evs = [ev("disbursement", "D", date(2025, 1, 1), amount="12345")]
    evs = [replace(e, loan_id="L2") for e in evs]
    assert replay(t, evs, date(2025, 1, 30)).balances.interest == D("81.07")
    assert replay(t, evs, date(2025, 1, 30), options=Options(rounding="daily")).balances.interest == D("81.00")


def test_postings_balance_and_tie_to_balances(terms, disbursed):
    evs = disbursed + [
        ev("fee", "F1", date(2025, 2, 20), amount="35"),
        ev("payment", "P1", date(2025, 2, 21), amount="200"),
        ev("waiver", "W1", date(2025, 3, 1), amount="10", bucket="interest"),
        ev("payment", "P2", date(2025, 3, 15), amount="1100"),
    ]
    res = replay(terms, evs, date(2025, 3, 31))
    L.assert_balanced(res.postings)
    gl = L.balances(res.postings, date(2025, 3, 31))
    assert gl[L.LOANS] == res.balances.principal
    assert gl[L.INTEREST_RECEIVABLE] == res.balances.interest
    assert gl.get(L.FEES_RECEIVABLE, D(0)) == res.balances.fees


def test_charge_off_stops_accrual_and_later_cash_is_recovery(terms, disbursed):
    evs = disbursed + [ev("charge_off", "CO", date(2025, 6, 15)), ev("payment", "P9", date(2025, 7, 1), amount="250")]
    res = replay(terms, evs, date(2025, 8, 1))
    b = res.balances
    assert (b.status, b.principal, b.interest) == ("charged_off", D(0), D(0))
    assert res.allocations[-1].recovery == D("250")
    L.assert_balanced(res.postings)


def test_capitalising_modification_moves_interest_into_principal(terms, disbursed):
    evs = disbursed + [ev("modification", "M1", date(2025, 2, 15), capitalize_interest=True, new_rate="0.06", new_term_months=24)]
    res = replay(terms, evs, date(2025, 2, 15))
    assert res.balances.principal == D("12120.00")       # 120.00 of interest capitalised
    assert res.state.rate == D("0.06")
    assert len([i for i in res.state.installments if i.due_date > date(2025, 2, 15)]) == 24


def test_days_past_due(terms, disbursed):
    res = replay(terms, disbursed, date(2025, 2, 25))
    assert res.balances.dpd == 10
    inst = res.state.installments
    assert days_past_due(inst, inst[0].amount, date(2025, 2, 25)) == 0


def test_resume_from_checkpoint_equals_full_replay(terms, disbursed):
    first = disbursed + [ev("payment", "P1", date(2025, 2, 15), amount="1100")]
    later = [ev("fee", "F1", date(2025, 3, 3), amount="35"), ev("payment", "P2", date(2025, 3, 15), amount="1100")]
    ck = replay(terms, first, date(2025, 2, 28))
    state = LoanState.from_json(ck.state.to_json())
    assert not needs_full_replay(later, date(2025, 2, 28))
    resumed = replay(terms, later, date(2025, 3, 31), start=state)
    full = replay(terms, first + later, date(2025, 3, 31))
    assert resumed.balances == full.balances
    assert sum(p.amount for p in ck.postings + resumed.postings if p.account == L.INTEREST_RECEIVABLE) == full.balances.interest


def test_backdated_or_reversal_forces_full_replay():
    assert needs_full_replay([ev("payment", "P", date(2025, 2, 27), date(2025, 3, 2), amount="1")], date(2025, 2, 28))
    assert needs_full_replay([ev("reversal", "R", date(2025, 3, 2), ref="P")], date(2025, 2, 28))


def test_cent_rounding_is_translation_invariant():
    from loanrecon.money import cents

    x = D("100.005")
    assert cents(x) == D("100.01")
    assert cents(x - cents(x)) == D("0.00")          # ROUND_HALF_UP would give -0.01 and break the GL tie-out
    assert cents(D("-2.345")) == D("-2.34")
