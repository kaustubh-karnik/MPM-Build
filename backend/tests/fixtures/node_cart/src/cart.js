// Cart totals. Deliberate bug for agent tests: the coupon also discounts shipping.

function itemsTotal(items) {
  return items.reduce((sum, item) => sum + item.price * item.qty, 0);
}

function cartTotal(items, { shipping = 0, couponPercent = 0 } = {}) {
  const gross = itemsTotal(items) + shipping;
  const discounted = gross * (1 - couponPercent / 100); // BUG: should not discount shipping
  return Math.round(discounted * 100) / 100;
}

module.exports = { itemsTotal, cartTotal };
