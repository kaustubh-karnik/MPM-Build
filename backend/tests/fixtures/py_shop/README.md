# py_shop (test fixture)

A tiny Python repo with one known bug: `order_total` in `shop/orders.py` applies
the coupon discount twice, so `tests/test_orders.py::test_total_with_coupon_applies_discount_once`
fails. MPM's tests use it to check retrieval, test planning and (from Phase 2) the
agent fixing the bug end to end. Do not fix the bug here.
