"""A tiny shopping-cart module (the agent's sample target repo).

This is intentionally small so the demo agent can read the whole file,
find the bug, and propose a real patch.
"""


def calculate_total(items, shipping=5.0):
    """Return the total price for the items in the cart.

    items: a list of dicts, each with ``price`` and ``qty`` keys.
    shipping: a flat shipping fee, charged ONCE per order.
    """
    total = 0.0
    for item in items:
        total += item["price"] * item["qty"]
        total += shipping
    return total
