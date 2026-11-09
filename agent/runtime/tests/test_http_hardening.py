"""Exercise real HTTP parsing in memory; no listener or network permission needed."""
import contextlib
import io
import json
import pathlib
import tempfile
import types
import unittest
from unittest import mock

from rizq_agent import web


class Connection:
    def __init__(self, raw):
        self.input = io.BytesIO(raw)
        self.output = bytearray()

    def makefile(self, *args):
        return self.input

    def sendall(self, data):
        self.output.extend(data)


def request(path="/setup/", host="127.0.0.1:8000", extra="", method="GET", body=b""):
    headers = (f"Host: {host}\r\n" if host is not None else "") + extra
    raw = f"{method} {path} HTTP/1.1\r\n{headers}Connection: close\r\n\r\n".encode() + body
    connection = Connection(raw)
    with contextlib.redirect_stdout(io.StringIO()):
        web.Handler(connection, ("127.0.0.1", 12345), types.SimpleNamespace(server_port=8000))
    head, data = bytes(connection.output).split(b"\r\n\r\n", 1)
    return int(head.split(b" ")[1]), head.decode(), data


class HTTPHardening(unittest.TestCase):
    def test_setup_and_its_shared_assets_are_served(self):
        for path in ("/setup", "/setup/", "/web/setup.js", "/web/setup.css",
                     "/web/setup-entry.js", "/assets/rizq-boot.js", "/assets/rizq-design.css", "/pos/"):
            with self.subTest(path=path):
                status, headers, body = request(path)
                self.assertEqual(status, 200)
                self.assertTrue(body)
                self.assertIn("X-Content-Type-Options: nosniff", headers)
                self.assertIn("X-Frame-Options: DENY", headers)
                self.assertIn("frame-ancestors 'none'", headers)
                self.assertIn("Referrer-Policy: no-referrer", headers)

    def test_rebinding_and_ambiguous_host_headers_are_rejected(self):
        for host in (None, "evil.example:8000", "127.0.0.1:9999", "127.0.0.1:8000/path",
                     "user@127.0.0.1:8000", "127.0.0.1:bad", "127.0.0.1:8000#x"):
            with self.subTest(host=host):
                self.assertEqual(request(host=host)[0], 403)
        self.assertEqual(request(extra="Host: localhost:8000\r\n")[0], 403)

    def test_local_and_explicit_lan_hosts_still_work(self):
        for host in ("localhost:8000", "192.168.1.20:8000", "[::1]:8000"):
            self.assertEqual(request(host=host)[0], 200)

    def test_cross_origin_login_is_rejected_before_authentication(self):
        for extra in ("Origin: http://evil.example\r\n", "Origin: null\r\n",
                      "Sec-Fetch-Site: cross-site\r\n"):
            with mock.patch.object(web.permissions, "login") as login:
                self.assertEqual(request("/api/auth/login", extra=extra, method="POST")[0], 403)
                login.assert_not_called()

    def test_same_origin_requests_and_cli_without_origin_still_work(self):
        self.assertEqual(request(extra="Origin: http://127.0.0.1:8000\r\n")[0], 200)
        self.assertEqual(request()[0], 200)

    def test_backups_and_non_public_files_are_not_downloadable(self):
        with tempfile.TemporaryDirectory() as directory:
            root = pathlib.Path(directory)
            for name in ("app.js.bak", ".env", "private.sqlite", "start.command", ".secret.js"):
                (root / name).write_text("private")
                with mock.patch.object(web, "POS", root):
                    self.assertEqual(request("/pos/" + name)[0], 404)
            (root / "public.js").write_text("// public")
            with mock.patch.object(web, "POS", root):
                self.assertEqual(request("/pos/public.js")[0], 200)
                self.assertEqual(request("/pos/../README.md")[0], 404)

    def test_invalid_json_shapes_and_negative_lengths_are_rejected(self):
        handler = web.Handler.__new__(web.Handler)
        for body in (b"[]", b"null", b'"text"'):
            handler.headers = {"Content-Length": str(len(body))}
            handler.rfile = io.BytesIO(body)
            with self.assertRaises(ValueError):
                handler.read_json()
        handler.headers = {"Content-Length": "-1"}
        with self.assertRaises(ValueError):
            handler.read_json()

    def test_download_tokens_do_not_appear_in_request_logs(self):
        handler = web.Handler.__new__(web.Handler)
        with contextlib.redirect_stdout(io.StringIO()) as output:
            handler.log_message('"%s" %s %s', "GET /api/export?token=secret-token HTTP/1.1", "200", "100")
        self.assertNotIn("secret-token", output.getvalue())
        self.assertIn("redacted", output.getvalue())

    def test_settings_write_does_not_follow_a_predictable_temporary_symlink(self):
        with tempfile.TemporaryDirectory() as directory:
            root = pathlib.Path(directory)
            target = root / "unrelated.txt"
            target.write_text("keep me")
            settings = root / "settings.json"
            settings.with_suffix(".json.tmp").symlink_to(target)
            with mock.patch.object(web, "AI_SETTINGS_FILE", settings), \
                 mock.patch.dict(web.AI_SETTINGS, provider="rules", model="", key=""):
                web.save_ai_settings()
            self.assertEqual(target.read_text(), "keep me")
            self.assertEqual(settings.stat().st_mode & 0o777, 0o600)
            self.assertEqual(json.loads(settings.read_text())["provider"], "rules")


if __name__ == "__main__":
    unittest.main()
