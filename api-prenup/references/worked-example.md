# Worked Example: Broken v2 Checkout Recovery

This walkthrough uses the bundled fixture in `examples/broken-v2-checkout/`.

## 1. Input Scenario

- `openapi_v1.json` defines:
  - `POST /v1/checkout` accepting `{cart_id, amount_cents, currency: ["USD","EUR","GBP"], coupon_code?}` and returning `200 {order_id, status, receipt_url}`.
  - `GET /v1/orders/{order_id}` accepting optional query `include_items` and returning `200 {order_id, total_cents, currency}`.
- `openapi_v2_breaking.json` introduces 5 breaking changes:
  1. Adds required request field `idempotency_key` on `POST /v1/checkout`.
  2. Drops `"GBP"` from `currency` enum.
  3. Removes `receipt_url` from `POST /v1/checkout` `200` response.
  4. Makes query parameter `include_items` required on `GET /v1/orders/{order_id}`.
  5. Removes `total_cents` from `GET /v1/orders/{order_id}` `200` response.
- `clients/billing_client.py` and `clients/web_checkout.ts` call both endpoints statically (`CONFIRMED_STATIC`) plus a dynamic dispatch wrapper (`SUSPECTED_DYNAMIC`).

## 2. Diff + Impact Command

```shell
prenup diff \
  --old examples/broken-v2-checkout/openapi_v1.json \
  --new examples/broken-v2-checkout/openapi_v2_breaking.json \
  --clients examples/broken-v2-checkout/clients \
  --verbose
```

Expected findings:
- `CONFIRMED_BREAKING` on `POST /v1/checkout` (`idempotency_key`, `currency` enum, `receipt_url`)
- `CONFIRMED_BREAKING` on `GET /v1/orders/{order_id}` (`include_items` became required, `total_cents` removed)
- `CONFIRMED_STATIC` receipts pointing to `billing_client.py:9`, `billing_client.py:19`, `web_checkout.ts:7`, `web_checkout.ts:21`
- `SUSPECTED_DYNAMIC` warnings at `billing_client.py:25` and `web_checkout.ts:26`

## 3. Repair + Ephemeral Verification (`prenup demo`)

Running `prenup demo --verbose`:
1. Generates v1 regression fixtures (`FIX-001` `POST /v1/checkout`, `FIX-002` `GET /v1/orders/ord_1001`).
2. Runs fixtures against `server_v2.py --mode broken` and catches both HTTP 422/400 failures.
3. Applies additive shims via `reconciler.generate_repairs(...)`.
4. Re-runs fixtures against `server_v2.py --mode repaired` and confirms `2/2` fixtures pass with v1 fields backfilled.
