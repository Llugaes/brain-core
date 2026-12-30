"""One-time, loopback-only launcher for external-brain settings."""

from __future__ import annotations

import hashlib
import hmac
import json
import math
import secrets
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from threading import Lock
from urllib.parse import urlsplit

UI = Path(__file__).with_name("brain_settings_ui")
ASSETS = {
    "/": ("index.html", "text/html; charset=utf-8"),
    "/settings.css": ("settings.css", "text/css; charset=utf-8"),
    "/settings.js": ("settings.js", "text/javascript; charset=utf-8"),
}
SESSION_SECONDS = 2 * 60 * 60
MAX_BODY = 16 * 1024
MODES = {"off", "local", "remote"}
OFF = {
    "mode": "off",
    "base_url": "",
    "model": "",
    "key": "",
    "benchmark": False,
    "reuse_key": False,
}


class InvalidSettings(ValueError):
    pass


class TestRequired(ValueError):
    pass


class SessionExpired(ValueError):
    pass


def clean_url(value):
    value = value.strip().rstrip("/")
    if (
        not value
        or "\\" in value
        or any(char.isspace() or ord(char) < 32 for char in value)
    ):
        raise InvalidSettings
    try:
        url = urlsplit(value)
        if (
            url.scheme not in {"http", "https"}
            or not url.hostname
            or url.username is not None
            or url.port == 0
            or "?" in value
            or "#" in value
        ):
            raise InvalidSettings
    except ValueError:
        raise InvalidSettings from None
    return value


def public_status(raw):
    mode = raw.get("mode", "off")
    url = ""
    if mode == "remote" and isinstance(raw.get("base_url"), str):
        try:
            url = clean_url(raw["base_url"])
        except InvalidSettings:
            pass
    return {
        "mode": mode if mode in MODES else "off",
        "base_url": url,
        "model": raw["model"][:256]
        if mode in {"remote", "local"} and isinstance(raw.get("model"), str)
        else "",
        "has_key": bool(url and raw.get("has_key")),
        "benchmark": mode == "remote" and raw.get("benchmark") is True,
        "local_ready": raw.get("local_ready") is True,
    }


def measurement(value):
    return (
        value
        if type(value) in {float, int} and math.isfinite(value) and value >= 0
        else None
    )


def settings_payload(raw, status):
    payload = OFF.copy()
    mode = raw.get("mode")
    if mode not in ("local", "remote"):
        raise InvalidSettings
    payload["mode"] = mode
    if mode == "local":
        return payload

    url, model, key = (raw.get(name, "") for name in ("base_url", "model", "key"))
    benchmark, reuse = (raw.get(name, False) for name in ("benchmark", "reuse_key"))
    if (
        not all(isinstance(value, str) for value in (url, model, key))
        or type(benchmark) is not bool
        or type(reuse) is not bool
        or len(url) > 2048
        or len(model) > 256
        or len(key) > 4096
        or not model.strip()
    ):
        raise InvalidSettings
    url = clean_url(url)
    if reuse and (key or not status["has_key"] or status["base_url"] != url):
        raise InvalidSettings
    payload.update(
        base_url=url, model=model.strip(), key=key, benchmark=benchmark, reuse_key=reuse
    )
    return payload


class SettingsServer(ThreadingHTTPServer):
    def __init__(self, backend, ttl=SESSION_SECONDS):
        super().__init__(("127.0.0.1", 0), SettingsHandler)
        self.backend = backend
        self.expires = time.monotonic() + ttl
        self.host = f"127.0.0.1:{self.server_port}"
        self.origin = f"http://{self.host}"
        self.grant = secrets.token_urlsafe(32)
        self.cookie = f"brain_settings_{secrets.token_hex(8)}"
        self.session = None
        self.csrf = secrets.token_urlsafe(32)
        self.operations = Lock()
        self.fingerprint_key = secrets.token_bytes(32)
        self.tested = None

    @property
    def link(self):
        return f"{self.origin}/#{self.grant}"

    @property
    def remaining(self):
        return max(0, self.expires - time.monotonic())

    def redeem(self, grant):
        with self.operations:
            if self.remaining and self.grant and matches(grant, self.grant):
                self.grant = None
                self.session = secrets.token_urlsafe(32)
                return self.session
        return None

    def configure(self, route, raw):
        with self.operations:
            if not self.remaining:
                raise SessionExpired
            if route == "/api/restore":
                self.tested = None
                self.backend.configure(OFF.copy(), save=True)
                return {}

            payload = settings_payload(raw, public_status(self.backend.status()))
            fingerprint = hmac.digest(
                self.fingerprint_key,
                json.dumps(payload, sort_keys=True).encode(),
                hashlib.sha256,
            )
            if route == "/api/save":
                if self.tested is None or not hmac.compare_digest(
                    fingerprint, self.tested
                ):
                    raise TestRequired
                self.tested = None
                self.backend.configure(payload, save=True)
                return {}

            self.tested = None
            # The connectivity check uses the same endpoint and model with public sample input only.
            result = self.backend.configure({**payload, "benchmark": False}, save=False)
            dimensions = result.get("dimensions")
            if type(dimensions) is not int or dimensions <= 0:
                raise ValueError
            self.tested = fingerprint
            return {"dimensions": dimensions, "ms": measurement(result.get("ms"))}

    def handle_error(self, request, client_address):
        # Never emit a traceback containing request data or backend diagnostics.
        pass


def matches(value, expected):
    return (
        isinstance(value, str)
        and value.isascii()
        and hmac.compare_digest(value, expected)
    )


class SettingsHandler(BaseHTTPRequestHandler):
    server: SettingsServer

    def setup(self):
        self.request.settimeout(10)
        super().setup()

    def log_message(self, format, *args):
        pass

    def reply(
        self, status, data, content_type="application/json; charset=utf-8", session=None
    ):
        if not isinstance(data, bytes):
            data = json.dumps(data, ensure_ascii=False, allow_nan=False).encode()
        self.send_response_only(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("Referrer-Policy", "no-referrer")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("X-Frame-Options", "DENY")
        self.send_header("Cross-Origin-Resource-Policy", "same-origin")
        self.send_header(
            "Content-Security-Policy",
            "default-src 'none'; script-src 'self'; style-src 'self'; connect-src 'self'; "
            "frame-ancestors 'none'; base-uri 'none'; form-action 'none'",
        )
        if session:
            self.send_header(
                "Set-Cookie",
                f"{self.server.cookie}={session}; Path=/api/; HttpOnly; SameSite=Strict; "
                f"Max-Age={int(self.server.remaining)}",
            )
        self.end_headers()
        self.wfile.write(data)

    def error(self, status, code):
        self.reply(status, {"error": code})

    def check_request(self, post=False):
        if self.headers.get_all("Host") != [self.server.host]:
            self.error(403, "forbidden")
            return False
        origin = self.headers.get_all("Origin")
        if (post or origin) and origin != [self.server.origin]:
            self.error(403, "forbidden")
            return False
        if not self.server.remaining:
            self.error(410, "expired")
            return False
        return True

    def authorized(self):
        if self.server.session:
            cookie_headers = self.headers.get_all("Cookie", [])
            for header in cookie_headers:
                for item in header.split(";"):
                    name, _, value = item.strip().partition("=")
                    if name == self.server.cookie and matches(
                        value, self.server.session
                    ):
                        return True
        self.error(401, "unauthorized")
        return False

    def read_json(self):
        lengths = self.headers.get_all("Content-Length", [])
        if (
            self.headers.get_all("Transfer-Encoding")
            or self.headers.get_all("Content-Type") != ["application/json"]
            or len(lengths) != 1
            or len(lengths[0]) > 5
            or not lengths[0].isascii()
            or not lengths[0].isdecimal()
            or not 0 < int(lengths[0]) <= MAX_BODY
        ):
            raise InvalidSettings
        data = json.loads(self.rfile.read(int(lengths[0])).decode("utf-8"))
        if not isinstance(data, dict):
            raise InvalidSettings
        return data

    def do_GET(self):
        if not self.check_request():
            return
        asset = ASSETS.get(self.path)
        if asset:
            name, content_type = asset
            self.reply(200, (UI / name).read_bytes(), content_type)
            return
        if self.path not in {"/api/status", "/api/comparison"}:
            self.error(404, "missing")
            return
        if not self.authorized():
            return
        try:
            if self.path == "/api/status":
                data = {
                    **public_status(self.server.backend.status()),
                    "csrf": self.server.csrf,
                }
            else:
                rows = []
                for row in self.server.backend.comparison() or []:
                    if isinstance(row, dict) and isinstance(row.get("label"), str):
                        rows.append(
                            {
                                "label": row["label"],
                                **{
                                    name: measurement(row.get(name))
                                    for name in (
                                        "hits",
                                        "positives",
                                        "false_hits",
                                        "negatives",
                                        "ms",
                                        "usd",
                                    )
                                },
                            }
                        )
                data = {"rows": rows}
        except Exception:  # noqa: BLE001 - never expose provider errors or secrets via HTTP.
            self.error(500, "unavailable")
            return
        self.reply(200, data)

    def do_POST(self):
        try:
            body = self.read_json()
        except (ValueError, OSError, RecursionError):
            self.error(400, "invalid")
            return
        if not self.check_request(post=True):
            return
        if self.path not in {"/api/session", "/api/test", "/api/save", "/api/restore"}:
            self.error(404, "missing")
            return
        if self.path != "/api/session":
            if not self.authorized():
                return
            csrf = self.headers.get_all("X-CSRF-Token", [])
            if len(csrf) != 1 or not matches(csrf[0], self.server.csrf):
                self.error(403, "forbidden")
                return
        if self.path == "/api/session":
            session = self.server.redeem(body.get("grant"))
            if session is None:
                self.error(401, "unauthorized")
            else:
                self.reply(200, {}, session=session)
            return
        try:
            data = self.server.configure(self.path, body)
        except InvalidSettings:
            self.error(400, "invalid")
        except TestRequired:
            self.error(409, "test_required")
        except SessionExpired:
            self.error(410, "expired")
        except Exception:  # noqa: BLE001 - never expose provider errors or secrets via HTTP.
            self.error(502, "unavailable")
        else:
            self.reply(200, data)


def main():
    import brain_vectors as bv

    with SettingsServer(bv) as server:
        print(server.link, flush=True)
        try:
            while server.remaining:
                server.timeout = server.remaining
                server.handle_request()
        except KeyboardInterrupt:
            pass


if __name__ == "__main__":
    main()
