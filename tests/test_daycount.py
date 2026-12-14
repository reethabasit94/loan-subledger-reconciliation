from datetime import date
from fractions import Fraction

import pytest

from loanrecon.daycount import day_count, year_fraction


@pytest.mark.parametrize(("start", "end", "conv", "days"), [
    (date(2025, 1, 31), date(2025, 2, 28), "30/360", 28),
    (date(2025, 1, 30), date(2025, 3, 31), "30/360", 60),     # D2=31 -> 30 because D1 is 30
    (date(2025, 1, 15), date(2025, 3, 31), "30/360", 76),     # D2 stays 31: D1 is not 30/31
    (date(2025, 1, 15), date(2025, 3, 31), "30E/360", 75),    # Eurobond: any 31st -> 30
    (date(2025, 1, 15), date(2025, 2, 15), "ACT/360", 31),
    (date(2025, 2, 28), date(2025, 3, 1), "30/360", 3),
])
def test_day_counts(start, end, conv, days):
    assert day_count(start, end, conv) == days


def test_year_fraction_bases():
    assert year_fraction(date(2024, 1, 1), date(2025, 1, 1), "ACT/365F") == Fraction(366, 365)
    assert year_fraction(date(2025, 1, 15), date(2025, 2, 15), "ACT/360") == Fraction(31, 360)


def test_unknown_convention_and_reversed_dates_rejected():
    with pytest.raises(ValueError):
        day_count(date(2025, 1, 1), date(2025, 2, 1), "ACT/ACT")
    with pytest.raises(ValueError):
        year_fraction(date(2025, 2, 1), date(2025, 1, 1), "30/360")
