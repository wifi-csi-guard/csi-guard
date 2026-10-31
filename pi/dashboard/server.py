"""Web dashboard: live detector + a small HTTP server (stdlib only, runs on the Pi).

Run: python -m pi.dashboard --model data/models/cnn_wifall.pt
Then open http://<pi or pc ip>:8000 on any device on the same network.

GET  /            the page (static/index.html)
GET  /api/state   current snapshot as JSON (the page polls this every second)
POST /api/ack     acknowledge the active fall alert
"""
from __future__ import annotations

import argparse
import json
import sys
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from pi.config import DEFAULT_DASHBOARD, DEFAULT_DETECTOR, DEFAULT_INGEST, DashboardConfig, IngestConfig
from pi.dashboard.state import DashboardState
from pi.detector import live

STATIC = Path(__file__).parent / "static"


def make_handler(state: DashboardState):
    class Handler(BaseHTTPRequestHandler):
        def _send(self, code: int, body: bytes, ctype: str) -> None:
            self.send_response(code)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(body)

        def do_GET(self):
            if self.path in ("/", "/index.html"):
                self._send(200, (STATIC / "index.html").read_bytes(), "text/html; charset=utf-8")
            elif self.path == "/api/state":
                self._send(200, json.dumps(state.snapshot(), ensure_ascii=False).encode(), "application/json")
            else:
                self._send(404, b"not found", "text/plain")

        def do_POST(self):
            if self.path == "/api/ack":
                state.acknowledge()
                self._send(200, b"{}", "application/json")
            else:
                self._send(404, b"not found", "text/plain")

        def log_message(self, *args):  # keep the console for detector output
            pass

    return Handler


def start_http(state: DashboardState, port: int, host: str = "0.0.0.0") -> ThreadingHTTPServer:
    httpd = ThreadingHTTPServer((host, port), make_handler(state))
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    return httpd


def print_alert(event: dict) -> None:
    print(f"*** ALERT: {event['text']} ***", flush=True)


def main() -> None:
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    ap = argparse.ArgumentParser(description="Live detector with a web dashboard")
    ap.add_argument("--model", default="data/models/cnn_wifall.pt")
    ap.add_argument("--port", type=int, default=DEFAULT_INGEST.port, help="UDP port for receivers")
    ap.add_argument("--http", type=int, default=DEFAULT_DASHBOARD.http_port, help="dashboard port")
    ap.add_argument("--no-hello", action="store_true")
    ap.add_argument("--log", help="also write every decision to this CSV")
    args = ap.parse_args()

    state = DashboardState(DashboardConfig(http_port=args.http), notifiers=[print_alert])
    httpd = start_http(state, args.http)
    print(f"dashboard on http://0.0.0.0:{args.http}", flush=True)
    ingest = IngestConfig(port=args.port, hello_interval_s=0 if args.no_hello else DEFAULT_INGEST.hello_interval_s)
    try:
        live.run(live.load_model(args.model), DEFAULT_DETECTOR, ingest, on_decision=state.on_decision,
                 on_status=state.on_status, on_start=state.attach, log_path=args.log)
    finally:
        httpd.shutdown()


if __name__ == "__main__":
    main()
