"""Shared HTTP plumbing for the loopback UI (review page, studio, future preview endpoints).

Every server binds 127.0.0.1 only. GET / static routes rely on the Host header check
(``local_only``); mutating POST endpoints additionally require the per-session token
header (``authorized``). Endpoint code raises ValueError/OSError/... and lets the
handler map it to ``400 {"error": ...}`` using :data:`API_ERRORS`.
"""
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import subprocess
from pathlib import Path


STATIC_DIR = Path(__file__).with_name("static")

# 端点里的业务异常统一转成 400 {"error": ...}，前端 fetch 的 !response.ok 分支按此显示。
API_ERRORS = (OSError, ValueError, KeyError, TypeError, IndexError, AttributeError,
              RuntimeError, ImportError, subprocess.CalledProcessError, OverflowError)


def static_files(entries):
    """Load (route, filename, mime) entries into {route: (bytes, mime)}."""
    files = {route: ((STATIC_DIR / name).read_bytes(), mime) for route, name, mime in entries}
    files["/harmonica.ico"] = ((STATIC_DIR / "harmonica.ico").read_bytes(), "image/x-icon")
    return files


def loopback_server(handler):
    """HTTP server bound to 127.0.0.1 with an OS-assigned port (the handler is a class)."""
    return ThreadingHTTPServer(("127.0.0.1", 0), handler)


class LocalHandler(BaseHTTPRequestHandler):
    def valid_host(self):
        return self.headers.get("Host") == f"127.0.0.1:{self.server.server_port}"

    def reply(self, status, mime, body, filename=None):
        self.send_response(status)
        self.send_header("Content-Type", mime)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        if filename:
            self.send_header("Content-Disposition", f'attachment; filename="{filename}"')
        self.end_headers()
        try:
            self.wfile.write(body)
        except (BrokenPipeError, ConnectionResetError):
            pass

    def send_json(self, status, obj):
        self.reply(status, "application/json; charset=utf-8", json.dumps(obj).encode())

    def log_message(self, *args):
        pass

    # ---- 所有端点共用的守卫与请求体读取（旧代码里 review/studio 各写了一份） ----

    def local_only(self):
        """Reject requests whose Host header is not this loopback server (sends 403 itself)."""
        if self.valid_host():
            return True
        self.send_error(403)
        return False

    def authorized(self, header, token):
        """Require the loopback Host *and* the session token header; send 403 and return False otherwise."""
        if self.valid_host() and self.headers.get(header) == token:
            return True
        self.send_error(403)
        return False

    def read_body(self, limit, what="请求"):
        """Read a bounded request body; raise ValueError on an invalid size or a short read."""
        try:
            size = int(self.headers.get("Content-Length", "0"))
        except ValueError:
            raise ValueError(f"{what}大小无效。") from None
        if not 0 < size <= limit:
            raise ValueError(f"{what}大小无效。")
        body = self.rfile.read(size)
        if len(body) != size:
            raise ValueError(f"{what}数据不完整。")
        return body

    def read_json(self, limit=65536, what="请求"):
        """Read and parse a bounded JSON body (invalid JSON raises ValueError)."""
        body = self.read_body(limit, what)
        try:
            return json.loads(body)
        except ValueError as exc:
            raise ValueError(f"{what} JSON 无效：{exc}") from exc
