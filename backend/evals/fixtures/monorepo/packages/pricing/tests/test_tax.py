from pricing.tax import tax_for, with_tax


def test_zero_band():
    assert tax_for(100, "zero") == 0


def test_standard_tax():
    assert tax_for(100) == 20


def test_with_reduced_tax():
    assert with_tax(100, "reduced") == 105
