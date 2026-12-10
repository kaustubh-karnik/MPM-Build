import pytest

from shop.payments import apply_discount, charge


def test_apply_discount():
    assert apply_discount(200, 25) == 150


def test_apply_discount_rejects_bad_percent():
    with pytest.raises(ValueError):
        apply_discount(100, 120)


def test_charge_insufficient_funds():
    with pytest.raises(ValueError):
        charge(10, 5)
