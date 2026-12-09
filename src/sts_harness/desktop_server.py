from __future__ import annotations

import hmac
import json
import secrets
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

from .canonical import strict_json_loads
from .desktop_state import DesktopConflict, DesktopState

ASSETS = {"/": ("index.html", "text/html; charset=utf-8"),
          "/styles.css": ("styles.css", "text/css; charset=utf-8"),
          "/app.mjs": ("app.mjs", "text/javascript; charset=utf-8"),
          "/ui_model.mjs": ("ui_model.mjs", "text/javascript; charset=utf-8"),
          "/spire.svg": ("spire.svg", "image/svg+xml")}


def create_server(state: DesktopState, port: int = 0) -> ThreadingHTTPServer:
    assets = Path(__file__).with_name("desktop_web")
    token = secrets.token_urlsafe(32)

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *_):
            pass  # Never log capability headers or payloads.

        def send(self, code: int, data, content_type="application/json; charset=utf-8"):
            payload = data if isinstance(data, bytes) else json.dumps(data, ensure_ascii=False).encode("utf-8")
            self.send_response(code)
            self.send_header("Content-Type", content_type)
            self.send_header("Content-Length", str(len(payload)))
            self.send_header("Cache-Control", "no-store")
            self.send_header("X-Content-Type-Options", "nosniff")
            self.send_header("Referrer-Policy", "no-referrer")
            self.send_header("Content-Security-Policy", "default-src 'self'; script-src 'self'; style-src 'self'; img-src 'self'; connect-src 'self'; object-src 'none'; base-uri 'none'; frame-ancestors 'none'")
            self.end_headers()
            try:
                self.wfile.write(payload)
            except (BrokenPipeError, ConnectionResetError):
                pass

        def trusted_origin(self) -> bool:
            expected_host = f"127.0.0.1:{self.server.server_address[1]}"
            return (self.headers.get("Host") == expected_host
                    and self.headers.get("Origin") in {None, f"http://{expected_host}"})

        def authorized(self) -> bool:
            return self.trusted_origin() and hmac.compare_digest(self.headers.get("X-Spire-Token", ""), token)

        def do_GET(self):
            if not self.trusted_origin():
                self.send(403, {"error": "来源不受信任"})
                return
            parsed = urlsplit(self.path)
            if parsed.path == "/api/state":
                if not self.authorized():
                    self.send(403, {"error": "窗口授权已失效，请重新打开应用"})
                    return
                try:
                    after = int(parse_qs(parsed.query).get("after", ["0"])[0])
                    if after < 0: raise ValueError()
                    self.send(200, state.snapshot(after))
                except ValueError:
                    self.send(400, {"error": "记录游标不正确"})
                return
            if parsed.path in ASSETS:
                name, mime = ASSETS[parsed.path]
                self.send(200, (assets / name).read_bytes(), mime)
            else:
                self.send(404, {"error": "未找到资源"})

        def do_POST(self):
            if not self.authorized():
                self.send(403, {"error": "窗口授权或来源不正确"})
                return
            if self.path != "/api/command":
                self.send(404, {"error": "未找到操作"})
                return
            if self.headers.get("Content-Type", "").split(";", 1)[0] != "application/json":
                self.send(415, {"error": "只接受 JSON 请求"})
                return
            try:
                length = int(self.headers.get("Content-Length", "0"))
                if not 1 <= length <= 16384:
                    self.send(413, {"error": "消息过长"})
                    return
                body = strict_json_loads(self.rfile.read(length).decode("utf-8"))
                self.send(200, state.command(body))
            except DesktopConflict as exc:
                self.send(409, {"error": str(exc)})
            except (ValueError, UnicodeError, TypeError) as exc:
                self.send(400, {"error": str(exc)})
            except Exception:
                self.send(500, {"error": "操作失败，请查看本机运行记录"})

    server = ThreadingHTTPServer(("127.0.0.1", port), Handler)
    server.daemon_threads = True
    server.capability = token
    return server
