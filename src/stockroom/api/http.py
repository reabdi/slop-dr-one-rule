"""Minimal JSON-over-HTTP server built on ``http.server``."""

from __future__ import annotations

import json
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qsl, urlsplit

from stockroom.api.routes import Router
from stockroom.log import get_logger
from stockroom.services.container import Services

logger = get_logger(__name__)

MAX_BODY_BYTES = 1_000_000


def make_handler(router: Router) -> type[BaseHTTPRequestHandler]:
    class Handler(BaseHTTPRequestHandler):
        server_version = "stockroom"

        def _serve(self, method: str) -> None:
            parts = urlsplit(self.path)
            query = dict(parse_qsl(parts.query))
            length = int(self.headers.get("Content-Length") or 0)
            if length > MAX_BODY_BYTES:
                self._send(413, {"error": "request body too large"})
                return
            body = self.rfile.read(length) if length else b""
            status, payload = router.handle(method, parts.path, query, body)
            self._send(status, payload)

        def _send(self, status: int, payload: object) -> None:
            data = json.dumps(payload).encode("utf-8")
            self.send_response(status)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

        def do_GET(self) -> None:
            self._serve("GET")

        def do_POST(self) -> None:
            self._serve("POST")

        def do_PATCH(self) -> None:
            self._serve("PATCH")

        def log_message(self, format: str, *args: object) -> None:
            logger.info("%s %s", self.address_string(), format % args)

    return Handler


def serve(services: Services) -> None:
    settings = services.settings
    server = ThreadingHTTPServer(
        (settings.http_host, settings.http_port), make_handler(Router(services))
    )
    logger.info("listening on http://%s:%d", settings.http_host, settings.http_port)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        logger.info("shutting down")
    finally:
        server.server_close()
        services.close()
