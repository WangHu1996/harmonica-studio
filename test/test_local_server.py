import http.client
import json
import sys
import threading
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from web.local_web import API_ERRORS, STATIC_DIR, LocalHandler, loopback_server, static_files

TOKEN = "session-token"


class DemoHandler(LocalHandler):
    """A tiny endpoint exercising the shared guards/body helpers."""

    def do_GET(self):
        if not self.local_only():
            return
        if self.path == "/json":
            return self.send_json(200, {"ok": True})
        if self.path == "/fail":
            try:
                raise ValueError("坏请求")
            except API_ERRORS as exc:
                return self.send_json(400, {"error": str(exc)})
        if self.path == "/secret":
            if not self.authorized("X-Key", TOKEN):
                return
            return self.send_json(200, {"ok": True})
        self.send_error(404)

    def do_POST(self):
        if not self.authorized("X-Key", TOKEN):
            return
        try:
            data = self.read_json(20)
        except API_ERRORS as exc:
            return self.send_json(400, {"error": str(exc)})
        return self.send_json(200, data)


class LocalServerTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.server = loopback_server(DemoHandler)
        cls.port = cls.server.server_port
        cls.thread = threading.Thread(target=cls.server.serve_forever, daemon=True)
        cls.thread.start()

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown()
        cls.server.server_close()
        cls.thread.join(timeout=5)

    def request(self, method, path, body=None, headers=None, host=None):
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=5)
        if host is None:
            conn.request(method, path, body=body, headers=headers or {})
        else:
            conn.putrequest(method, path, skip_host=True)
            conn.putheader("Host", host)
            if body is not None:
                conn.putheader("Content-Length", str(len(body)))
            for key, value in (headers or {}).items():
                conn.putheader(key, value)
            conn.endheaders(body)
        response = conn.getresponse()
        payload = response.read()
        conn.close()
        return response.status, payload

    def test_json_errors_are_mapped_to_400(self):
        status, body = self.request("GET", "/json")
        self.assertEqual((status, json.loads(body)), (200, {"ok": True}))
        status, body = self.request("GET", "/fail")
        self.assertEqual((status, json.loads(body)), (400, {"error": "坏请求"}))
        status, _ = self.request("GET", "/nope")
        self.assertEqual(status, 404)

    def test_local_only_rejects_foreign_host(self):
        status, _ = self.request("GET", "/json", host="evil.example")
        self.assertEqual(status, 403)
        status, _ = self.request("GET", "/json", host=f"127.0.0.1:{self.port}")
        self.assertEqual(status, 200)

    def test_authorized_requires_host_and_token(self):
        status, _ = self.request("GET", "/secret")
        self.assertEqual(status, 403)
        status, _ = self.request("GET", "/secret", headers={"X-Key": "wrong"})
        self.assertEqual(status, 403)
        status, body = self.request("GET", "/secret", headers={"X-Key": TOKEN})
        self.assertEqual((status, json.loads(body)["ok"]), (200, True))

    def test_read_json_limits_and_errors(self):
        good = json.dumps({"value": "值"}, ensure_ascii=False).encode("utf-8")
        status, body = self.request("POST", "/echo", body=good, headers={"X-Key": TOKEN})
        self.assertEqual((status, json.loads(body)), (200, {"value": "值"}))
        status, body = self.request("POST", "/echo", body=good)      # 缺少 token
        self.assertEqual(status, 403)
        status, body = self.request("POST", "/echo", body=b"x" * 21, headers={"X-Key": TOKEN})
        self.assertEqual(status, 400)
        self.assertIn("error", json.loads(body))
        status, body = self.request("POST", "/echo", body=b"{not json", headers={"X-Key": TOKEN})
        self.assertEqual(status, 400)
        status, _ = self.request("POST", "/echo", body=b"{}", headers={"X-Key": TOKEN,
                                                                       "Content-Length": "0"})
        self.assertEqual(status, 400)

    def test_static_files_helper(self):
        table = static_files((("/review", "review.html", "text/html; charset=utf-8"),))
        body, mime = table["/review"]
        self.assertEqual(body, (STATIC_DIR / "review.html").read_bytes())
        self.assertEqual(mime, "text/html; charset=utf-8")


if __name__ == "__main__":
    unittest.main()
