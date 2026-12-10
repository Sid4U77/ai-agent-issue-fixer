# Issue: Cart total is too high when buying multiple items

**Summary:** Shipping is charged once per item instead of once per order,
so the cart total is too high whenever a customer buys more than one item.

**Steps to reproduce:**
1. Add three line items to the cart: $10, $10 and $5 (goods = $25).
2. Check out with the default $5 shipping.
3. Expected total: **$30.00** ($25 goods + $5 shipping once).
4. Actual total: **$40.00** ($25 goods + $5 shipping x 3 line items).

**Notes:**
- A single-item order totals correctly, so the bug only shows up with
  multiple items.
- The relevant code is probably in `sample_app/cart.py`, in
  `calculate_total()`.
- Shipping is a flat fee and should be added once, after the loop that
  adds up the items — not inside that loop.
