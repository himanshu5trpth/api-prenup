"""Sample Python billing client using requests and httpx against v1 checkout endpoints."""

import httpx
import requests

BASE_URL = "https://billing.internal"


def submit_checkout(cart_id: str, amount_cents: int, currency: str = "GBP") -> str:
    resp = requests.post(
        f"{BASE_URL}/v1/checkout",
        json={"cart_id": cart_id, "amount_cents": amount_cents, "currency": currency},
        timeout=5,
    )
    resp.raise_for_status()
    return resp.json()["receipt_url"]


def fetch_order_total(order_id: str) -> int:
    resp = httpx.get(f"{BASE_URL}/v1/orders/{order_id}", timeout=5)
    resp.raise_for_status()
    return int(resp.json()["total_cents"])


def dispatch_dynamic_billing(endpoint: str, payload: dict) -> dict:
    resp = requests.request("POST", f"{BASE_URL}/v1/{endpoint}", json=payload, timeout=5)
    return resp.json()
