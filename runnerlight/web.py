"""The dashboard: one page, read only, behind a password."""
import hashlib
import hmac
import json
import logging
import os
import secrets
import ssl
import threading
import time
from http import cookies
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlencode

from . import __version__, numbers, report
from .sites import summary
from .sso import Refused, SingleSignOn

log = logging.getLogger("runnerlight")
STATIC = os.path.join(os.path.dirname(os.path.abspath(__file__)), "static")
FILES = {"/": ("index.html", "text/html; charset=utf-8"), "/app.js": ("app.js", "text/javascript; charset=utf-8"),
         "/app.css": ("app.css", "text/css; charset=utf-8"), "/login": ("login.html", "text/html; charset=utf-8")}
SESSION = 12 * 3600
TRIES, TRIES_WINDOW = 8, 300


def hash_password(password):
    salt = secrets.token_bytes(16)
    return "scrypt$%s$%s" % (salt.hex(), _derive(password, salt).hex())


def _derive(password, salt):
    return hashlib.scrypt(password.encode(), salt=salt, n=2 ** 14, r=8, p=1, dklen=32)


def password_matches(password, stored):
    try:
        kind, salt, digest = stored.strip().split("$")
        return kind == "scrypt" and hmac.compare_digest(_derive(password, bytes.fromhex(salt)), bytes.fromhex(digest))
    except ValueError:
        return False


class Gate:
    """Sessions live in memory: a restart signs everybody out."""

    def __init__(self, password_file, password_text=""):
        self._file, self._text = password_file, password_text
        self._sessions, self._tries = {}, {}
        self._lock = threading.Lock()

    def sign_in(self, password, address):
        now = time.time()
        with self._lock:
            tries = [t for t in self._tries.get(address, []) if now - t < TRIES_WINDOW]
            if len(tries) >= TRIES:
                return None, "Too many tries. Wait five minutes."
            self._tries[address] = tries + [now]
            if len(self._tries) > 10000:
                self._tries = {address: self._tries[address]}
        if self._text:
            right = hmac.compare_digest(hashlib.sha256(password.encode()).digest(), hashlib.sha256(self._text.encode()).digest())
        else:
            try:
                with open(self._file, encoding="ascii") as handle:
                    right = password_matches(password, handle.read())
            except (OSError, UnicodeDecodeError, TypeError):
                return None, "No password is set yet. Run: runnerlight set-password"
        if not right:
            return None, "That password is not right."
        with self._lock:
            self._tries.pop(address, None)
        return self.let_in(), ""

    def let_in(self):
        token, now = secrets.token_urlsafe(32), time.time()
        with self._lock:
            self._sessions = {k: v for k, v in self._sessions.items() if v > now}
            self._sessions[self._mark(token)] = now + SESSION
        return token

    @staticmethod
    def _mark(token):
        return hashlib.sha256(token.encode()).hexdigest()

    def allows(self, token):
        if not token:
            return False
        with self._lock:
            return self._sessions.get(self._mark(token), 0) > time.time()

    def sign_out(self, token):
        with self._lock:
            self._sessions.pop(self._mark(token or ""), None)


def overview(config, store, watcher, now=None):
    now = now or time.time()
    day = now - 86400
    return dict(watcher.state(), now=now, version=__version__, gitlab=config.gitlab_url,
                waiting_minutes=config.waiting_minutes, poll_seconds=config.poll_seconds,
                open=store.open_jobs(), failed=store.failed_since(day), day=store.totals(day),
                by_project=store.projects(now - 7 * 86400), alerts=store.alerts_open())


def make_server(config, store, watcher, no_password=False):
    """no_password: for `try` and `demo`, which only this machine can reach."""
    gate = Gate(config.password_file, config.password_text)
    # secure: people reach this over https, here or at a proxy in front, so cookies may insist on it.
    secure = bool(config.tls_cert) or bool(config.sso and config.sso["public_url"].startswith("https:"))
    sso = SingleSignOn(config.sso) if config.sso else None

    def sso_on():
        return bool(sso) and watcher.state()["licence"]["paid"]

    class Handler(BaseHTTPRequestHandler):
        server_version, sys_version = "runnerlight", ""
        timeout = 30

        def log_message(self, form, *args):
            log.debug("%s %s", self.address_string(), form % args)

        def _answer(self, code, body=b"", kind="application/json", extra=()):
            self.send_response(code)
            for name, value in (("Content-Type", kind), ("Content-Length", str(len(body))),
                                ("Cache-Control", "no-store"), ("X-Content-Type-Options", "nosniff"),
                                ("Referrer-Policy", "no-referrer"), ("X-Frame-Options", "DENY"),
                                ("Content-Security-Policy", "default-src 'none'; script-src 'self'; style-src 'self'; "
                                 "connect-src 'self'; form-action 'self'; base-uri 'none'; frame-ancestors 'none'")):
                self.send_header(name, value)
            for name, value in extra:
                self.send_header(name, value)
            self.end_headers()
            if self.command != "HEAD":
                self.wfile.write(body)

        def _may_look(self):
            if no_password:
                # A web page elsewhere could point its own name at 127.0.0.1; its name gives it away.
                return self.headers.get("Host", "").rsplit(":", 1)[0] in ("127.0.0.1", "localhost")
            return gate.allows(self._token())

        def _json(self, code, value):
            self._answer(code, json.dumps(value).encode())

        def _token(self, name="runnerlight"):
            try:
                jar = cookies.SimpleCookie(self.headers.get("Cookie", ""))
            except cookies.CookieError:
                return ""
            return jar[name].value if name in jar else ""

        def _cookie(self, value, age, name="runnerlight"):
            # Lax, so that the way back from the sign-in provider brings it. Nothing here changes on a GET.
            return ("Set-Cookie", "%s=%s; Path=/; HttpOnly; SameSite=Lax; Max-Age=%d%s" % (
                name, value, age, "; Secure" if secure else ""))

        def _go(self, where, extra=()):
            self._answer(303, extra=[("Location", where)] + list(extra))

        def _file(self, path):
            name, kind = FILES[path]
            with open(os.path.join(STATIC, name), "rb") as handle:
                self._answer(200, handle.read(), kind)

        def do_GET(self):
            path = self.path.split("?")[0]
            if path == "/healthz":
                return self._json(200, {"ok": True, "version": __version__})
            if path in ("/login", "/app.css", "/app.js"):
                return self._file(path)
            if path == "/api/door":
                return self._json(200, {"sso": sso_on()})
            if path == "/metrics" and config.metrics:
                return self._answer(200, numbers.text(overview(config, store, watcher)).encode(), "text/plain; version=0.0.4; charset=utf-8")
            if path == "/api/site":
                return self._site()
            if path.startswith("/sso/"):
                return self._sso(path)
            if not self._may_look():
                return self._go("/login") if path == "/" else self._json(401, {"error": "sign in first"})
            if path == "/":
                return self._file(path)
            if path == "/api/overview":
                return self._json(200, overview(config, store, watcher))
            if path == "/report.txt":
                return self._answer(200, report.text(store, advice=watcher.state()["advice"], cost=watcher.state()["cost"]).encode() + b"\n", "text/plain; charset=utf-8")
            self._json(404, {"error": "not found"})

        do_HEAD = do_GET

        def _site(self):
            kind, _, key = self.headers.get("Authorization", "").partition(" ")
            if not config.site_key or kind != "Bearer" or not hmac.compare_digest(key.encode(), config.site_key.encode()):
                return self._json(401, {"error": "wrong key"})
            self._json(200, summary(overview(config, store, watcher)))

        def _sso(self, path):
            if not sso_on():
                return self._json(404, {"error": "not found"})
            try:
                if path == "/sso/start":
                    where, browser = sso.start()
                    return self._go(where, [self._cookie(browser, 600, "runnerlight_sso")])
                if path == "/sso/back":
                    given = parse_qs(self.path.partition("?")[2])
                    name = sso.finish(given.get("state", [""])[0], given.get("code", [""])[0], self._token("runnerlight_sso"))
                    log.info("signed in: %r", name)
                    return self._go("/", [self._cookie(gate.let_in(), SESSION), self._cookie("", 0, "runnerlight_sso")])
            except Refused as error:
                log.warning("sign-in refused: %s", error)
                return self._go("/login?" + urlencode({"no": str(error)}))
            self._json(404, {"error": "not found"})

        def do_POST(self):
            size = self.headers.get("Content-Length", "0")
            if not size.isdigit() or int(size) > 4096:
                self.close_connection = True
                return self._json(413, {"error": "too large"})
            body = self.rfile.read(int(size))
            if self.path == "/login":
                password = parse_qs(body.decode("utf-8", "replace")).get("password", [""])[0]
                token, problem = gate.sign_in(password, self.client_address[0])
                if not token:
                    return self._json(403, {"error": problem})
                return self._answer(200, b'{"ok": true}', extra=[self._cookie(token, SESSION)])
            if self.path == "/logout":
                gate.sign_out(self._token())
                return self._go("/login", [self._cookie("", 0)])
            self._json(404, {"error": "not found"})

    class Server(ThreadingHTTPServer):
        daemon_threads = True

        def get_request(self):
            sock, address = super().get_request()
            sock.settimeout(30)
            return sock, address

        def finish_request(self, request, address):
            # The TLS greeting happens in the request's own thread: a silent client cannot hold up the others.
            if config.tls_cert:
                request = tls.wrap_socket(request, server_side=True)
            super().finish_request(request, address)
            if config.tls_cert:
                try:
                    request.unwrap()
                except (OSError, ValueError):
                    pass

        def handle_error(self, request, address):
            log.debug("connection from %s ended", address[0], exc_info=True)

    if ":" in config.listen_host:
        import socket
        Server.address_family = socket.AF_INET6
    if config.tls_cert:
        tls = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        tls.minimum_version = ssl.TLSVersion.TLSv1_2
        tls.load_cert_chain(config.tls_cert, config.tls_key)
    return Server((config.listen_host, config.listen_port), Handler)
