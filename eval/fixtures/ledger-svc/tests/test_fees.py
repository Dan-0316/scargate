import pytest

from ledger.fees import calculate_fee


@pytest.mark.parametrize("amount, rate, expected", [
    (10_000, 250, 250),
    (1_000, 125, 13),
    (2, 100, 1),
    (9_900, 0, 0),
])
def test_standard_charge(amount, rate, expected):
    assert calculate_fee(amount, rate) == expected


def test_invalid_rate():
    with pytest.raises(ValueError):
        calculate_fee(100, -1)
