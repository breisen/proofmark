"""Tests for the HTTP server's guards: DNS-rebinding protection (Host and Origin) on every address, a token required to
bind anything but loopback, and the bearer check whenever a token is set. The app is served by uvicorn in this process.
Run: `python -m unittest tests/test_server_security.py` with the project's dependencies installed."""
import http.client
import json
import logging
import os
import socket
import sys
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from proofmark_mcp import server as srv  # noqa: E402
from proofmark_mcp.server import MAIN_PATH, build_app  # noqa: E402

INIT = json.dumps({"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {
    "protocolVersion": "2025-06-18", "capabilities": {}, "clientInfo": {"name": "security-test", "version": "0"}}})
TOKEN = "s3cret-token-for-tests-only"


def setUpModule():
    logging.getLogger("mcp").setLevel(logging.ERROR)  # each refused request logs a warning; the asserts cover them


def free_port():
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


class Served:
    """build_app(**kw) served by uvicorn on 127.0.0.1 in a thread."""

    def __init__(self, **kw):
        import uvicorn
        self.port = free_port()
        self.server = uvicorn.Server(uvicorn.Config(build_app(**kw), host="127.0.0.1", port=self.port,
                                                    log_level="warning"))
        self.thread = threading.Thread(target=self.server.run, daemon=True)

    def __enter__(self):
        self.thread.start()
        for _ in range(200):
            if self.server.started:
                return self
            time.sleep(0.05)
        raise RuntimeError("uvicorn didn't start")

    def __exit__(self, *exc):
        self.server.should_exit = True
        self.thread.join(timeout=10)

    def request(self, method="POST", path=MAIN_PATH, host=None, headers=None, body=INIT):
        """One raw request, so the Host header is whatever the test says. Returns (status, body text)."""
        c = http.client.HTTPConnection("127.0.0.1", self.port, timeout=30)
        try:
            c.putrequest(method, path, skip_host=True, skip_accept_encoding=True)
            c.putheader("Host", host or f"127.0.0.1:{self.port}")
            h = {"Content-Type": "application/json", "Accept": "application/json, text/event-stream"}
            h.update(headers or {})
            data = body.encode("utf-8") if method == "POST" else b""
            if method == "POST":
                h["Content-Length"] = str(len(data))
            for k, v in h.items():
                c.putheader(k, v)
            c.endheaders(data if data else None)
            r = c.getresponse()
            return r.status, r.read().decode("utf-8", "replace")
        finally:
            c.close()


def clean_env():
    """No token or extra hosts from the machine running the tests."""
    return mock.patch.dict(os.environ, {srv.TOKEN_ENV: "", srv.ALLOWED_HOSTS_ENV: ""})


class Rebinding(unittest.TestCase):
    def setUp(self):
        p = clean_env()
        p.start()
        self.addCleanup(p.stop)

    def test_loopback_accepts_its_own_host_and_refuses_a_foreign_one(self):
        with Served() as s:
            status, body = s.request()
            self.assertEqual(status, 200, body)
            self.assertIn('"result"', body)
            self.assertEqual(s.request(host=f"localhost:{s.port}")[0], 200)
            self.assertEqual(s.request(host="evil.example")[0], 421)
            self.assertEqual(s.request(host=f"evil.example:{s.port}")[0], 421)
            self.assertEqual(s.request(path="/mcp/dev", host="attacker.test:80")[0], 421)

    def test_a_foreign_origin_is_refused(self):
        with Served() as s:
            self.assertEqual(s.request(headers={"Origin": "https://evil.example"})[0], 403)
            self.assertEqual(s.request(headers={"Origin": f"http://127.0.0.1:{s.port}"})[0], 403)  # pages too

    def test_allowed_hosts_adds_hosts_and_origins(self):
        with mock.patch.dict(os.environ, {srv.ALLOWED_HOSTS_ENV: "mcp.example.test, https://ui.example.test"}):
            with Served() as s:
                self.assertEqual(s.request(host="mcp.example.test")[0], 200)
                self.assertEqual(s.request(host="mcp.example.test:8443")[0], 200)
                self.assertEqual(s.request(host="other.example.test")[0], 421)
                self.assertEqual(s.request(headers={"Origin": "https://ui.example.test"})[0], 200)
                self.assertEqual(s.request(headers={"Origin": "https://mcp.example.test"})[0], 200)
                self.assertEqual(s.request(headers={"Origin": "https://evil.example"})[0], 403)

    def test_protection_is_on_for_every_bind_address(self):
        for host in ("127.0.0.1", "0.0.0.0", "192.0.2.10", "::"):
            st = srv.security_settings(host)
            self.assertTrue(st.enable_dns_rebinding_protection, host)
            self.assertIn("127.0.0.1:*", st.allowed_hosts)
            self.assertNotIn("evil.example", st.allowed_hosts)
        st = srv.security_settings("192.0.2.10", ["fe80::1", "[::2]:9000", "h.test:81"])
        self.assertIn("192.0.2.10:*", st.allowed_hosts)
        self.assertIn("[fe80::1]:*", st.allowed_hosts)
        self.assertIn("[::2]:9000", st.allowed_hosts)
        self.assertNotIn("[::2]:9000:*", st.allowed_hosts)
        self.assertIn("h.test:81", st.allowed_hosts)
        self.assertNotIn("h.test:*", st.allowed_hosts)
        self.assertNotIn("0.0.0.0:*", srv.security_settings("0.0.0.0").allowed_hosts)


class Token(unittest.TestCase):
    def setUp(self):
        p = clean_env()
        p.start()
        self.addCleanup(p.stop)

    def test_a_non_loopback_host_without_a_token_refuses_to_start(self):
        for host in ("0.0.0.0", "::", "192.0.2.10", "example.test"):
            with self.assertRaises(ValueError, msg=host) as cm:
                build_app(host=host)
            self.assertIn(srv.TOKEN_ENV, str(cm.exception))
        for host in ("127.0.0.1", "localhost", "::1", "127.0.0.2"):
            build_app(host=host)  # loopback needs none
        build_app(host="0.0.0.0", token=TOKEN)
        with mock.patch.dict(os.environ, {srv.TOKEN_ENV: TOKEN}):
            build_app(host="0.0.0.0")
        with mock.patch.dict(os.environ, {srv.TOKEN_ENV: "   "}):  # blank is no token
            with self.assertRaises(ValueError):
                build_app(host="0.0.0.0")

    def test_main_exits_without_serving(self):
        import uvicorn
        with mock.patch.object(uvicorn, "run") as run, mock.patch("sys.stdout"), mock.patch("sys.stderr"):
            with self.assertRaises(SystemExit) as cm:
                srv.main(["--host", "0.0.0.0", "--port", "1"])
        self.assertEqual(cm.exception.code, 2)
        run.assert_not_called()

    def test_a_wrong_or_missing_token_is_refused_and_the_right_one_works(self):
        with Served(token=TOKEN) as s:
            for headers in ({}, {"Authorization": "Bearer wrong"}, {"Authorization": f"Basic {TOKEN}"},
                            {"Authorization": TOKEN}, {"Authorization": f"Bearer {TOKEN}x"},
                            {"Authorization": "Bearer "}):
                status, body = s.request(headers=headers)
                self.assertEqual(status, 401, (headers, body))
            self.assertEqual(s.request(method="GET", path="/health")[0], 401)
            status, body = s.request(headers={"Authorization": f"Bearer {TOKEN}"})
            self.assertEqual(status, 200, body)
            self.assertIn('"result"', body)
            self.assertEqual(s.request(headers={"Authorization": f"bearer {TOKEN}"})[0], 200)
            self.assertEqual(s.request(method="GET", path="/health",
                                       headers={"Authorization": f"Bearer {TOKEN}"})[0], 200)
            # The token doesn't switch off the Host check.
            self.assertEqual(s.request(host="evil.example", headers={"Authorization": f"Bearer {TOKEN}"})[0], 421)

    def test_the_token_comes_from_the_environment(self):
        with mock.patch.dict(os.environ, {srv.TOKEN_ENV: TOKEN}):
            with Served() as s:
                self.assertEqual(s.request()[0], 401)
                self.assertEqual(s.request(headers={"Authorization": f"Bearer {TOKEN}"})[0], 200)

    def test_without_a_token_loopback_needs_no_header(self):
        with Served() as s:
            self.assertEqual(s.request(method="GET", path="/health")[0], 200)


if __name__ == "__main__":
    unittest.main()
