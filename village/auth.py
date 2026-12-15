"""Dashboard login, needed once the dashboard is reachable from the internet.

data/web_auth.json holds a salted PBKDF2 hash of the password and the secret
that signs login cookies (never the password itself). Changing the password
replaces the secret, which logs every browser out. Set it with
`python -m village password`.
"""
import hashlib
import hmac
import json
import os
import secrets
import threading
import time

PATH = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
                    "data", "web_auth.json")
ITERATIONS = 300_000
SESSION_SECONDS = 14 * 24 * 3600
COOKIE = "village_session"
MIN_PASSWORD = 10
MAX_FAILS = 5                # per address, then locked out for LOCK_SECONDS
LOCK_SECONDS = 15 * 60
MAX_FAILS_TOTAL = 30         # from all addresses within LOCK_SECONDS


def _hash(password, salt, iterations):
    return hashlib.pbkdf2_hmac("sha256", password.encode(), bytes.fromhex(salt), iterations).hex()


def set_password(password, path=PATH):
    if len(password) < MIN_PASSWORD:
        raise ValueError(f"the password needs at least {MIN_PASSWORD} characters")
    salt = secrets.token_hex(16)
    cfg = {"salt": salt, "iterations": ITERATIONS, "hash": _hash(password, salt, ITERATIONS),
           "secret": secrets.token_hex(32)}
    os.makedirs(os.path.dirname(path), exist_ok=True)
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(cfg, f)
    os.replace(tmp, path)
    return cfg


def load(path=PATH):
    """The stored login, or None when no password was set (nobody can log in)."""
    try:
        with open(path, encoding="utf-8") as f:
            return json.load(f)
    except (OSError, ValueError):
        return None


def check_password(cfg, password):
    return bool(cfg) and isinstance(password, str) and hmac.compare_digest(
        _hash(password, cfg["salt"], cfg["iterations"]), cfg["hash"])


def _sign(cfg, expires):
    return hmac.new(bytes.fromhex(cfg["secret"]), str(expires).encode(), hashlib.sha256).hexdigest()


def make_token(cfg, now=None):
    expires = int(now if now is not None else time.time()) + SESSION_SECONDS
    return f"{expires}.{_sign(cfg, expires)}"


def valid_token(cfg, token, now=None):
    if not cfg or not token or token.count(".") != 1:
        return False
    expires, sig = token.split(".")
    if not expires.isascii() or not expires.isdigit():
        return False
    return (int(expires) > (now if now is not None else time.time())
            and hmac.compare_digest(_sign(cfg, int(expires)), sig))


class Limiter:
    """Slows down password guessing, per address and overall."""

    def __init__(self, clock=time.time):
        self.clock = clock
        self.fails = {}
        self.lock = threading.Lock()

    def _recent(self, now):
        cut = now - LOCK_SECONDS
        self.fails = {ip: kept for ip, times in self.fails.items()
                      if (kept := [t for t in times if t > cut])}

    def allowed(self, ip):
        with self.lock:
            self._recent(self.clock())
            return (len(self.fails.get(ip, ())) < MAX_FAILS
                    and sum(map(len, self.fails.values())) < MAX_FAILS_TOTAL)

    def failed(self, ip):
        with self.lock:
            self.fails.setdefault(ip, []).append(self.clock())

    def passed(self, ip):
        with self.lock:
            self.fails.pop(ip, None)
