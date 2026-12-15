import http.client
import json
import os
import shutil
import tempfile
import threading
import unittest

from village import auth, web


class TokenTest(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.dir)
        self.path = os.path.join(self.dir, "auth.json")
        self.cfg = auth.set_password("correct horse", self.path)

    def test_password_is_not_stored(self):
        with open(self.path, encoding="utf-8") as f:
            self.assertNotIn("correct horse", f.read())
        self.assertTrue(auth.check_password(self.cfg, "correct horse"))
        self.assertFalse(auth.check_password(self.cfg, "wrong"))
        self.assertFalse(auth.check_password(None, "correct horse"))

    def test_short_password_is_refused(self):
        with self.assertRaises(ValueError):
            auth.set_password("short", self.path)

    def test_tokens(self):
        token = auth.make_token(self.cfg, now=1000)
        self.assertTrue(auth.valid_token(self.cfg, token, now=1001))
        self.assertFalse(auth.valid_token(self.cfg, token, now=1000 + auth.SESSION_SECONDS))
        expires, sig = token.split(".")
        self.assertFalse(auth.valid_token(self.cfg, f"{int(expires) + 1}.{sig}", now=1001))
        self.assertFalse(auth.valid_token(self.cfg, "junk", now=1001))
        other = auth.set_password("another password", self.path)
        self.assertFalse(auth.valid_token(other, token, now=1001))   # new password: logged out

    def test_limiter_locks_out_then_recovers(self):
        now = [0.0]
        lim = auth.Limiter(clock=lambda: now[0])
        for _ in range(auth.MAX_FAILS):
            self.assertTrue(lim.allowed("1.1.1.1"))
            lim.failed("1.1.1.1")
        self.assertFalse(lim.allowed("1.1.1.1"))
        self.assertTrue(lim.allowed("2.2.2.2"))
        now[0] = auth.LOCK_SECONDS + 1
        self.assertTrue(lim.allowed("1.1.1.1"))


class GateTest(unittest.TestCase):
    TUNNEL = {"Host": "x.trycloudflare.com", "Cf-Connecting-Ip": "203.0.113.9",
              "Cf-Ray": "abc", "X-Forwarded-Proto": "https"}

    def setUp(self):
        self.dir = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.dir)
        path = os.path.join(self.dir, "auth.json")
        auth.set_password("correct horse", path)
        self.httpd = web.serve("127.0.0.1", 0, os.path.join(self.dir, "v.db"), watch=False)
        for name, value in (("auth_path", path), ("limiter", auth.Limiter())):
            p = getattr(web.Handler, name)
            setattr(web.Handler, name, value)
            self.addCleanup(setattr, web.Handler, name, p)
        threading.Thread(target=self.httpd.serve_forever, daemon=True).start()
        self.addCleanup(self.httpd.server_close)
        self.addCleanup(self.httpd.shutdown)

    def req(self, method, path, headers=None, body=None):
        c = http.client.HTTPConnection("127.0.0.1", self.httpd.server_port, timeout=10)
        c.request(method, path, body=None if body is None else json.dumps(body), headers=headers or {})
        r = c.getresponse()
        data = r.read()
        c.close()
        return r, data

    def login(self, password="correct horse"):
        return self.req("POST", "/api/login", {**self.TUNNEL, "X-Village": "1"}, {"password": password})

    def test_this_pc_needs_no_login(self):
        self.assertEqual(self.req("GET", "/api/settings")[0].status, 200)

    def test_internet_visitor_is_blocked_everywhere(self):
        self.assertEqual(self.req("GET", "/api/settings", self.TUNNEL)[0].status, 401)
        self.assertEqual(self.req("POST", "/api/farm/stop", {**self.TUNNEL, "X-Village": "1"}, {})[0].status, 401)
        r = self.req("GET", "/", self.TUNNEL)[0]
        self.assertEqual((r.status, r.getheader("Location")), (302, "/login"))
        self.assertEqual(self.req("GET", "/app.js", self.TUNNEL)[0].status, 302)
        self.assertEqual(self.req("GET", "/login", self.TUNNEL)[0].status, 200)

    def test_forged_host_or_partial_headers_are_not_local(self):
        self.assertEqual(self.req("GET", "/api/settings", {"Host": "evil.example"})[0].status, 401)
        self.assertEqual(self.req("GET", "/api/settings", {"Host": "localhost", "Cf-Ray": "1"})[0].status, 401)

    def test_login_opens_the_dashboard(self):
        self.assertEqual(self.login("wrong password")[0].status, 401)
        r = self.login()[0]
        self.assertEqual(r.status, 200)
        cookie = r.getheader("Set-Cookie")
        for flag in ("HttpOnly", "Secure", "SameSite=Lax"):
            self.assertIn(flag, cookie)
        headers = {**self.TUNNEL, "Cookie": cookie.split(";")[0]}
        self.assertEqual(self.req("GET", "/api/settings", headers)[0].status, 200)

    def test_guessing_is_locked_out(self):
        for _ in range(auth.MAX_FAILS):
            self.assertEqual(self.login("wrong password")[0].status, 401)
        self.assertEqual(self.login()[0].status, 429)


if __name__ == "__main__":
    unittest.main()
