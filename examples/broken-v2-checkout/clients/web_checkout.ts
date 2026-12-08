// Sample TypeScript web checkout client using fetch and axios against v1 endpoints.

declare const API_BASE: string;
declare const axios: any;

export async function startWebCheckout(cartId: string, amountCents: number) {
  const res = await fetch(`${API_BASE}/v1/checkout`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({
      cart_id: cartId,
      amount_cents: amountCents,
      currency: "USD",
    }),
  });
  const data = await res.json();
  return data.receipt_url;
}

export async function loadOrderSummary(orderId: string) {
  const res = await axios.get(`${API_BASE}/v1/orders/${orderId}`);
  return res.data.total_cents;
}

export async function callDynamicEndpoint(targetPath: string, payload: unknown) {
  return fetch(targetPath, {
    method: "POST",
    body: JSON.stringify(payload),
  });
}
