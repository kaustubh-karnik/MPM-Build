const test = require("node:test");
const assert = require("node:assert");
const { itemsTotal, cartTotal } = require("../src/cart");

const ITEMS = [{ price: 20, qty: 5 }];

test("itemsTotal sums price * qty", () => {
  assert.strictEqual(itemsTotal(ITEMS), 100);
});

test("cartTotal adds shipping", () => {
  assert.strictEqual(cartTotal(ITEMS, { shipping: 10 }), 110);
});

test("coupon does not discount shipping", () => {
  // Fails until src/cart.js is fixed (gives 99).
  assert.strictEqual(cartTotal(ITEMS, { shipping: 10, couponPercent: 10 }), 100);
});
