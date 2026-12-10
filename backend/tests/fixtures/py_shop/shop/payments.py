def apply_discount(amount, percent):
    if not 0 <= percent <= 100:
        raise ValueError("percent must be between 0 and 100")
    return amount * (100 - percent) / 100


def charge(amount, balance):
    if amount > balance:
        raise ValueError("insufficient funds")
    return balance - amount
