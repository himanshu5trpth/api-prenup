"""Ephemeral stdlib HTTP server supporting both broken v2 and backward-compatible repaired v2 verification."""

from __future__ import annotations

import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any
from urllib.parse import parse_qs, urlparse


class _CheckoutHandler(BaseHTTPRequestHandler):
    mode: str = "broken"

    def log_message(self, format: str, *args: Any) -> None:
        return

    def _send_json(self, status: int, payload: dict[str, Any]) -> None:
        body = json.dumps(payload).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_POST(self) -> None:
        parsed = urlparse(self.path)
        if parsed.path != "/v1/checkout":
            self._send_json(404, {"error": "route_not_found"})
            return

        length = int(self.headers.get("Content-Length", "0"))
        raw = self.rfile.read(length).decode("utf-8", errors="replace") if length > 0 else "{}"
        try:
            data = json.loads(raw) if raw.strip() else {}
        except json.JSONDecodeError:
            self._send_json(400, {"error": "invalid_json"})
            return

        if self.mode == "broken":
            if "idempotency_key" not in data:
                self._send_json(422, {"error": "missing required field: idempotency_key"})
                return
            if data.get("currency") not in ("USD", "EUR"):
                self._send_json(422, {"error": "unsupported currency"})
                return
            self._send_json(
                200,
                {
                    "order_id": "ord_1001",
                    "status": "confirmed",
                    "invoice_link": "https://billing.example.com/inv/ord_1001",
                },
            )
            return

        # Repaired mode: honor v1 callers with backward-compatible shims
        currency = data.get("currency", "USD")
        if currency not in ("USD", "EUR", "GBP"):
            self._send_json(422, {"error": "unsupported currency"})
            return
        self._send_json(
            200,
            {
                "order_id": "ord_1001",
                "status": "confirmed",
                "receipt_url": "https://billing.example.com/receipts/ord_1001",
                "invoice_link": "https://billing.example.com/inv/ord_1001",
            },
        )

    def do_GET(self) -> None:
        parsed = urlparse(self.path)
        if not parsed.path.startswith("/v1/orders/"):
            self._send_json(404, {"error": "route_not_found"})
            return

        order_id = parsed.path.split("/v1/orders/", 1)[1].strip("/") or "ord_1001"
        qs = parse_qs(parsed.query)

        if self.mode == "broken":
            if "include_items" not in qs:
                self._send_json(400, {"error": "missing required query parameter: include_items"})
                return
            self._send_json(
                200,
                {
                    "order_id": order_id,
                    "total_amount": "49.00",
                    "currency": "USD",
                },
            )
            return

        # Repaired mode: optional include_items + backfilled total_cents
        self._send_json(
            200,
            {
                "order_id": order_id,
                "total_cents": 4900,
                "total_amount": "49.00",
                "currency": "USD",
            },
        )


class EphemeralCheckoutServer:
    """Context manager running an ephemeral local checkout server in 'broken' or 'repaired' mode."""

    def __init__(self, mode: str = "broken") -> None:
        if mode not in ("broken", "repaired"):
            raise ValueError(f"Unsupported mode: {mode!r}")
        self.mode = mode
        self._server: ThreadingHTTPServer | None = None
        self._thread: threading.Thread | None = None
        self.base_url: str = ""

    def __enter__(self) -> "EphemeralCheckoutServer":
        handler_cls = type(f"CheckoutHandler_{self.mode}", (_CheckoutHandler,), {"mode": self.mode})
        self._server = ThreadingHTTPServer(("127.0.0.1", 0), handler_cls)
        host, port = self._server.server_address
        self.base_url = f"http://{host}:{port}"
        self._thread = threading.Thread(target=self._server.serve_forever, daemon=True)
        self._thread.start()
        return self

    def __exit__(self, exc_type: Any, exc: Any, tb: Any) -> None:
        if self._server is not None:
            self._server.shutdown()
            self._server.server_close()
            self._server = None
        if self._thread is not None:
            self._thread.join(timeout=2)
            self._thread = None


if __name__ == "__main__":
    import argparse

    parser = argparse.ArgumentParser(description="Run example checkout v2 server.")
    parser.add_argument("--mode", choices=["broken", "repaired"], default="broken")
    parser.add_argument("--port", type=int, default=8099)
    ns = parser.parse_args()
    handler = type("CLIHandler", (_CheckoutHandler,), {"mode": ns.mode})
    srv = ThreadingHTTPServer(("127.0.0.1", ns.port), handler)
    print(f"Serving checkout v2 ({ns.mode}) on http://127.0.0.1:{ns.port}")
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        srv.server_close()
