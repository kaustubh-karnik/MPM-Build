"""Order totals for a tiny shop. Contains a deliberate bug for agent tests:
the coupon discount is applied twice when a coupon code is given."""

from shop.payments import apply_discount


def subtotal(items):
    return sum(item["price"] * item["qty"] for item in items)


def order_total(items, coupon_percent=0):
    total = subtotal(items)
    if coupon_percent:
        total = apply_discount(total, coupon_percent)
        total = apply_discount(total, coupon_percent)  # BUG: discount applied twice
    return round(total, 2)
