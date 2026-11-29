from __future__ import annotations

import argparse
import json
import mimetypes
import sys
import time
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import urlparse

PROJECT_ROOT = Path(__file__).resolve().parents[1]
SRC = PROJECT_ROOT / "src"
if str(SRC) not in sys.path:
    sys.path.insert(0, str(SRC))

from lmc_agent_trader.config import load_json
from lmc_agent_trader.settings import Settings
from lmc_agent_trader.storage.database import Database
from lmc_agent_trader.ui.remote_console import build_remote_payload

WEB_ROOT = PROJECT_ROOT / "web" / "remote"
STARTED_MONOTONIC = time.monotonic()


def _json_bytes(value: object) -> bytes:
    return json.dumps(value, separators=(",", ":"), default=str).encode("utf-8")


def make_handler(settings: Settings, database: Database):
    class Handler(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def log_message(self, fmt: str, *args: object) -> None:
            return

        def _send_bytes(
            self,
            payload: bytes,
            *,
            content_type: str,
            status: HTTPStatus = HTTPStatus.OK,
            cache_control: str = "no-store",
        ) -> None:
            self.send_response(status)
            self.send_header("Content-Type", content_type)
            self.send_header("Cache-Control", cache_control)
            self.send_header("X-Content-Type-Options", "nosniff")
            self.send_header("X-Frame-Options", "DENY")
            self.send_header("Referrer-Policy", "no-referrer")
            self.send_header("Content-Security-Policy", "default-src 'self'; connect-src 'self'; img-src 'self' data:; style-src 'self'; script-src 'self'; font-src 'self'; base-uri 'none'; frame-ancestors 'none'")
            self.send_header("Content-Length", str(len(payload)))
            self.end_headers()
            self.wfile.write(payload)

        def _payload(self) -> dict[str, object]:
            return build_remote_payload(
                settings,
                database,
                started_monotonic=STARTED_MONOTONIC,
            )

        def _serve_asset(self, relative: str) -> bool:
            requested = (WEB_ROOT / relative).resolve()
            try:
                requested.relative_to(WEB_ROOT.resolve())
            except ValueError:
                self.send_error(HTTPStatus.NOT_FOUND)
                return True
            if not requested.is_file():
                return False
            content_type = mimetypes.guess_type(requested.name)[0] or "application/octet-stream"
            if requested.suffix == ".webmanifest":
                content_type = "application/manifest+json"
            cache = "public, max-age=3600" if requested.name not in {"index.html", "sw.js"} else "no-cache"
            self._send_bytes(requested.read_bytes(), content_type=content_type, cache_control=cache)
            return True

        def do_GET(self) -> None:
            path = urlparse(self.path).path
            if path in {"/", "/index.html"}:
                self._serve_asset("index.html")
                return
            if path in {"/styles.css", "/app.js", "/manifest.webmanifest", "/sw.js", "/icon.svg"}:
                if self._serve_asset(path.lstrip("/")):
                    return
            if path in {"/api/console", "/state"}:
                self._send_bytes(_json_bytes(self._payload()), content_type="application/json; charset=utf-8")
                return
            if path == "/api/trades":
                self._send_bytes(_json_bytes(database.recent_paper_trades(100)), content_type="application/json; charset=utf-8")
                return
            if path == "/api/events":
                self._send_bytes(_json_bytes(database.recent_paper_events(100)), content_type="application/json; charset=utf-8")
                return
            if path == "/healthz":
                payload = self._payload()
                health = payload.get("server_health") or {}
                status = HTTPStatus.OK if health.get("engine_status") not in {"ERROR"} else HTTPStatus.SERVICE_UNAVAILABLE
                self._send_bytes(_json_bytes(health), content_type="application/json; charset=utf-8", status=status)
                return
            if path == "/events":
                self.send_response(HTTPStatus.OK)
                self.send_header("Content-Type", "text/event-stream")
                self.send_header("Cache-Control", "no-cache")
                self.send_header("Connection", "keep-alive")
                self.send_header("X-Accel-Buffering", "no")
                self.end_headers()
                last = None
                try:
                    while True:
                        data = _json_bytes(self._payload())
                        if data != last:
                            self.wfile.write(b"data: " + data + b"\n\n")
                            last = data
                        else:
                            self.wfile.write(b": keepalive\n\n")
                        self.wfile.flush()
                        time.sleep(0.5)
                except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError):
                    pass
                return
            self.send_error(HTTPStatus.NOT_FOUND)

    return Handler


def main() -> int:
    parser = argparse.ArgumentParser(description="LMC mobile-first remote monitoring console")
    parser.add_argument("--host")
    parser.add_argument("--port", type=int)
    args = parser.parse_args()

    settings = Settings.from_env()
    cfg = load_json(settings.realtime_config_path)
    host = args.host or str(cfg.get("cockpit_host", "127.0.0.1"))
    port = args.port or int(cfg.get("cockpit_port", 8765))
    database = Database(settings.database_path)
    server = ThreadingHTTPServer((host, port), make_handler(settings, database))
    print(f"LMC Remote Console: http://{host}:{port}")
    print("Mobile, trades, activity and health are served from one read-only console.")
    try:
        server.serve_forever(poll_interval=0.25)
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
