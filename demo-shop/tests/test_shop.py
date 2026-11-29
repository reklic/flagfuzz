"""Tests for the demo shop.

They are written as invariants that must hold in *every* flag state: each test reads the
live flags from the shop and adjusts its expectation. That is what lets FlagFuzz run the
same suite under every combination.
"""

import os

import pytest
import requests

SHOP = os.environ.get("SHOP_URL", "http://localhost:5001").rstrip("/")
PRICES = {"tee": 1999, "mug": 1250, "cap": 2400, "sticker": 300}
SHIPPING = 599
FREE_FROM = 5000


@pytest.fixture()
def flags():
    return requests.get(f"{SHOP}/api/flags", timeout=10).json()


def cart(items, promo=None):
    resp = requests.post(f"{SHOP}/api/cart", json={"items": items, "promo": promo}, timeout=10)
    assert resp.status_code == 200, f"cart returned HTTP {resp.status_code}"
    return resp.json()


def checkout(items, promo=None):
    resp = requests.post(f"{SHOP}/api/checkout", json={"items": items, "promo": promo}, timeout=10)
    assert resp.status_code == 200, f"checkout returned HTTP {resp.status_code}"
    return resp.json()


def cents(cart_json, field):
    """Read a money field in cents from either cart engine."""
    if cart_json["engine"] == "v2":
        return cart_json[f"{field}_cents"]
    return round(cart_json[field] * 100)


def test_catalog_lists_all_products():
    catalog = requests.get(f"{SHOP}/api/catalog", timeout=10).json()
    assert set(catalog) == set(PRICES)


def test_cart_subtotal_matches_catalog():
    c = cart([{"sku": "tee", "qty": 2}, {"sku": "sticker", "qty": 3}])
    assert cents(c, "subtotal") == 2 * 1999 + 3 * 300


def test_cart_total_adds_up():
    c = cart([{"sku": "cap", "qty": 1}, {"sku": "mug", "qty": 1}], promo="SAVE10")
    assert cents(c, "total") == cents(c, "subtotal") - cents(c, "discount") + cents(c, "shipping")


def test_empty_cart_costs_nothing():
    assert cents(cart([]), "total") == 0


def test_promo_code_follows_flag(flags):
    c = cart([{"sku": "cap", "qty": 1}], promo="SAVE10")
    expected = 240 if flags["promo_codes"] else 0
    assert cents(c, "discount") == expected


def test_unknown_promo_code_never_discounts():
    assert cents(cart([{"sku": "cap", "qty": 1}], promo="FREESTUFF"), "discount") == 0


def test_small_order_always_pays_shipping():
    assert cents(cart([{"sku": "mug", "qty": 1}]), "shipping") == SHIPPING


def test_large_order_shipping_follows_flag(flags):
    c = cart([{"sku": "cap", "qty": 3}])
    expected = 0 if flags["free_shipping"] else SHIPPING
    assert cents(c, "shipping") == expected


def test_free_shipping_needs_fifty_dollars_actually_paid(flags):
    # $51.00 of goods; with SAVE10 the customer pays $45.90 for them, which is under the threshold.
    c = cart([{"sku": "cap", "qty": 2}, {"sku": "sticker", "qty": 1}], promo="SAVE10")
    paid_for_goods = cents(c, "subtotal") - cents(c, "discount")
    if flags["free_shipping"] and paid_for_goods >= FREE_FROM:
        assert cents(c, "shipping") == 0
    else:
        assert cents(c, "shipping") == SHIPPING


def test_checkout_charges_cart_total():
    items = [{"sku": "tee", "qty": 2}, {"sku": "mug", "qty": 1}]
    assert checkout(items)["charged_cents"] == cents(cart(items), "total")


def test_checkout_with_promo_charges_discounted_total():
    items = [{"sku": "cap", "qty": 1}]
    assert checkout(items, promo="SAVE10")["charged_cents"] == cents(cart(items, promo="SAVE10"), "total")


def test_checkout_reports_paid():
    assert checkout([{"sku": "sticker", "qty": 1}])["status"] == "paid"


def test_checkout_path_follows_flag(flags):
    expected = "express" if flags["express_checkout"] else "standard"
    assert checkout([{"sku": "mug", "qty": 2}])["path"] == expected


def test_storefront_theme_follows_flag(flags):
    html = requests.get(f"{SHOP}/", timeout=10).text
    expected = "dark" if flags["dark_mode"] else "light"
    assert f'data-theme="{expected}"' in html
