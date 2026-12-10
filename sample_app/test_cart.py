"""Tests for sample_app.cart.

Run from the project root with:  python -m sample_app.test_cart
(or: python sample_app/test_cart.py)

Before the fix these tests FAIL; after the fix they PASS.
"""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from sample_app.cart import calculate_total


def test_multiple_items_shipping_charged_once():
    # 1 x $10 + 1 x $10 + 1 x $5 = $25 of goods, plus $5 shipping ONCE = $30.
    items = [{"price": 10.0, "qty": 1}, {"price": 10.0, "qty": 1}, {"price": 5.0, "qty": 1}]
    assert calculate_total(items) == 30.0, (
        f"expected $30.00, got ${calculate_total(items):.2f} "
        "(shipping charged per item?)"
    )


def test_single_item():
    items = [{"price": 10.0, "qty": 1}]
    assert calculate_total(items) == 15.0


def test_custom_shipping():
    items = [{"price": 20.0, "qty": 2}, {"price": 20.0, "qty": 2}]
    # $80 of goods + $10 shipping once = $90 (buggy code gives $100).
    assert calculate_total(items, shipping=10.0) == 90.0


if __name__ == "__main__":
    for test in (
        test_multiple_items_shipping_charged_once,
        test_single_item,
        test_custom_shipping,
    ):
        test()
        print(f"PASS: {test.__name__}")
    print("All cart tests passed.")
