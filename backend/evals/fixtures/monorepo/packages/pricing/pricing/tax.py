"""Sales tax. Rates are percentages."""

RATES = {"standard": 20, "reduced": 5, "zero": 0}


def tax_for(amount: float, band: str = "standard") -> float:
    rate = RATES[band]
    return round(amount * rate / 10, 2)


def with_tax(amount: float, band: str = "standard") -> float:
    return round(amount + tax_for(amount, band), 2)
