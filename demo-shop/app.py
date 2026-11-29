"""Demo storefront for FlagFuzz.

A tiny shop whose behaviour is controlled by five Flagsmith flags, read through the
official Flagsmith Python SDK on every request. Two pairs of flags hide interaction
bugs on purpose: each flag works alone, and the pair breaks. FlagFuzz finds them.
"""

from __future__ import annotations

import json
import os

from flask import Flask, jsonify, render_template_string, request
from flagsmith import Flagsmith
from flagsmith.models import DefaultFlag

API_URL = os.environ.get("FLAGSMITH_API_URL", "http://localhost:8000/api/v1/")
SHARED_FILE = os.path.join(os.environ.get("FLAGFUZZ_SHARED_DIR", "/shared"), "flagfuzz.json")
FLAG_NAMES = ["new_cart", "express_checkout", "promo_codes", "free_shipping", "dark_mode"]

CATALOG = {
    "tee": {"name": "Feature Flag Tee", "price_cents": 1999},
    "mug": {"name": "Toggle Mug", "price_cents": 1250},
    "cap": {"name": "Rollout Cap", "price_cents": 2400},
    "sticker": {"name": "Kill Switch Sticker", "price_cents": 300},
}
SHIPPING_CENTS = 599
FREE_SHIPPING_FROM_CENTS = 5000

app = Flask(__name__)
_clients: dict[str, Flagsmith] = {}


def environment_key() -> str | None:
    """From the environment, or from the file FlagFuzz writes once it has set things up."""
    key = os.environ.get("FLAGSMITH_ENVIRONMENT_KEY")
    if key:
        return key
    try:
        with open(SHARED_FILE) as fh:
            return json.load(fh)["environment_key"]
    except (OSError, ValueError, KeyError):
        return None


def get_flags() -> dict[str, bool]:
    key = environment_key()
    if not key:
        return {name: False for name in FLAG_NAMES}
    if key not in _clients:
        _clients[key] = Flagsmith(
            environment_key=key,
            api_url=API_URL,
            default_flag_handler=lambda name: DefaultFlag(enabled=False, value=None),
        )
    flags = _clients[key].get_environment_flags()
    return {name: bool(flags.is_feature_enabled(name)) for name in FLAG_NAMES}


def build_cart(items: list[dict], promo: str | None, flags: dict[str, bool]) -> dict:
    subtotal = sum(CATALOG[item["sku"]]["price_cents"] * int(item.get("qty", 1)) for item in items)

    discount = 0
    if promo and flags["promo_codes"] and promo.upper() == "SAVE10":
        discount = subtotal * 10 // 100

    shipping = SHIPPING_CENTS if items else 0
    # The free shipping threshold is checked against the pre-discount subtotal.
    if flags["free_shipping"] and subtotal >= FREE_SHIPPING_FROM_CENTS:
        shipping = 0

    total = subtotal - discount + shipping
    if flags["new_cart"]:
        # v2 cart engine: integer cents everywhere, new field names.
        return {
            "engine": "v2",
            "subtotal_cents": subtotal,
            "discount_cents": discount,
            "shipping_cents": shipping,
            "total_cents": total,
        }
    return {
        "engine": "v1",
        "subtotal": subtotal / 100,
        "discount": discount / 100,
        "shipping": shipping / 100,
        "total": total / 100,
    }


def charge(cart: dict, flags: dict[str, bool]) -> dict:
    if flags["express_checkout"]:
        # Express path, written against the v1 cart shape.
        amount = round(cart["total"] * 100)
        path = "express"
    else:
        amount = cart["total_cents"] if cart["engine"] == "v2" else round(cart["total"] * 100)
        path = "standard"
    return {"status": "paid", "charged_cents": amount, "path": path}


@app.get("/api/flags")
def api_flags():
    return jsonify(get_flags())


@app.get("/api/catalog")
def api_catalog():
    return jsonify(CATALOG)


@app.post("/api/cart")
def api_cart():
    body = request.get_json(force=True)
    return jsonify(build_cart(body.get("items", []), body.get("promo"), get_flags()))


@app.post("/api/checkout")
def api_checkout():
    body = request.get_json(force=True)
    flags = get_flags()
    cart = build_cart(body.get("items", []), body.get("promo"), flags)
    return jsonify(charge(cart, flags))


@app.get("/health")
def health():
    return jsonify({"ok": True, "configured": environment_key() is not None})


PAGE = """<!doctype html>
<html lang="en"><head><meta charset="utf-8"><title>Toggle Shop</title>
<meta name="viewport" content="width=device-width, initial-scale=1">
<style>
  body { font: 16px/1.5 system-ui, sans-serif; margin: 0; background: #f6f5f1; color: #1c1b19; }
  body.dark { background: #17171a; color: #ecebe7; }
  main { max-width: 640px; margin: 0 auto; padding: 32px 20px; }
  h1 { font-size: 22px; margin: 0 0 4px; }
  .muted { opacity: .65; font-size: 14px; }
  .card { background: #fff; border: 1px solid #0001; border-radius: 12px; padding: 16px 20px; margin: 16px 0; }
  .dark .card { background: #212126; border-color: #fff2; }
  .row { display: flex; justify-content: space-between; padding: 4px 0; }
  .total { font-weight: 600; border-top: 1px solid #0002; margin-top: 8px; padding-top: 8px; }
  .dark .total { border-color: #fff3; }
  .chip { display: inline-block; font: 12px ui-monospace, monospace; padding: 2px 8px; border-radius: 99px; margin: 2px 4px 2px 0; background: #0001; }
  .chip.on { background: #1f7a4d; color: #fff; }
  .dark .chip { background: #fff2; }
  button { font: inherit; padding: 10px 18px; border-radius: 8px; border: 0; background: #1c1b19; color: #fff; cursor: pointer; }
  .dark button { background: #ecebe7; color: #17171a; }
  .banner { background: #fde9a8; color: #5a4300; border-radius: 8px; padding: 8px 12px; margin: 12px 0; font-size: 14px; }
  #result { margin-top: 12px; font-weight: 600; }
  .bad { color: #c0392b; }
</style></head>
<body class="{{ 'dark' if flags.dark_mode else '' }}" data-theme="{{ 'dark' if flags.dark_mode else 'light' }}">
<main>
  <h1>Toggle Shop</h1>
  <div class="muted">Demo storefront. Every feature below is behind a Flagsmith flag.</div>
  <div style="margin-top:12px">{% for name, on in flags.items() %}<span class="chip {{ 'on' if on else '' }}">{{ name }}: {{ 'on' if on else 'off' }}</span>{% endfor %}</div>
  {% if flags.free_shipping %}<div class="banner">Free shipping on orders of $50 or more</div>{% endif %}
  <div class="card">
    {% for item in items %}<div class="row"><span>{{ item.qty }} x {{ catalog[item.sku].name }}</span><span>${{ '%.2f' % (catalog[item.sku].price_cents * item.qty / 100) }}</span></div>{% endfor %}
    {% if flags.promo_codes %}<div class="row muted"><span>Promo SAVE10</span><span>-${{ '%.2f' % discount }}</span></div>{% endif %}
    <div class="row muted"><span>Shipping</span><span>${{ '%.2f' % shipping }}</span></div>
    <div class="row total"><span>Total</span><span>${{ '%.2f' % total }}</span></div>
  </div>
  <button id="pay">{{ 'Express checkout' if flags.express_checkout else 'Checkout' }}</button>
  <div id="result"></div>
</main>
<script>
document.getElementById('pay').onclick = async () => {
  const out = document.getElementById('result');
  const res = await fetch('/api/checkout', {method: 'POST', headers: {'Content-Type': 'application/json'},
    body: JSON.stringify({items: {{ items | tojson }}, promo: {{ promo | tojson }} })});
  if (res.ok) { const d = await res.json(); out.className = ''; out.textContent = 'Paid $' + (d.charged_cents / 100).toFixed(2) + ' via ' + d.path + ' checkout'; }
  else { out.className = 'bad'; out.textContent = 'Checkout failed (HTTP ' + res.status + ')'; }
};
</script>
</body></html>"""


@app.get("/")
def home():
    flags = get_flags()
    items = [{"sku": "tee", "qty": 2}, {"sku": "mug", "qty": 1}]
    promo = "SAVE10" if flags["promo_codes"] else None
    cart = build_cart(items, promo, flags)
    cents = cart["engine"] == "v2"
    return render_template_string(
        PAGE,
        flags=flags,
        items=items,
        promo=promo,
        catalog=CATALOG,
        discount=cart["discount_cents"] / 100 if cents else cart["discount"],
        shipping=cart["shipping_cents"] / 100 if cents else cart["shipping"],
        total=cart["total_cents"] / 100 if cents else cart["total"],
    )


if __name__ == "__main__":
    app.run(host="0.0.0.0", port=int(os.environ.get("PORT", "5000")), threaded=True)
