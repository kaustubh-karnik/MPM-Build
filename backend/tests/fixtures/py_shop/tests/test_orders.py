from shop.orders import order_total, subtotal

ITEMS = [{"price": 50.0, "qty": 2}]


def test_subtotal():
    assert subtotal(ITEMS) == 100.0


def test_total_without_coupon():
    assert order_total(ITEMS) == 100.0


def test_total_with_coupon_applies_discount_once():
    # Fails until the double-discount bug in shop/orders.py is fixed (gives 81.0).
    assert order_total(ITEMS, coupon_percent=10) == 90.0
