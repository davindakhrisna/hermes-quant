"""Brain service: strategy runner, backtest, evaluator, self-improvement loop.

Phase 0 exposes only the liveness surface; the trading and research modules land
in later phases. It refuses to start without CORE_URL so a broken wiring fails
loudly instead of silently idling.
"""

import json
import os
import sys
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

VERSION = "0.0.1"


class Handler(BaseHTTPRequestHandler):
    server_version = "hermes-quant-brain/" + VERSION

    def do_GET(self) -> None:  # noqa: N802 - stdlib naming
        if self.path != "/healthz":
            self.send_error(404)
            return
        body = json.dumps({"status": "ok", "service": "brain", "version": VERSION}).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *args: object) -> None:
        return


def main() -> int:
    if not os.environ.get("CORE_URL"):
        print("brain: CORE_URL is required", file=sys.stderr)
        return 1
    port = int(os.environ.get("PORT", "8081"))
    print(f"brain listening on :{port}", flush=True)
    ThreadingHTTPServer(("0.0.0.0", port), Handler).serve_forever()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
