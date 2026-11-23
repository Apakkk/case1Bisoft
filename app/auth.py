"""Login: one middleware refuses every request without a valid session, apart from a short allowlist.

The allowlist holds the showroom home page (`/`, exactly), so the site opens on it, and one named route: a
carrier's page on the showroom (`/a-logistics`, `PUBLIC_ROUTE`). That route is public only when it is the one that
would handle the request; any route matched before it (`/docs`, `/admin`, ...) or added later stays locked.
Pages show locked links to the rest while logged out (`is_logged_in`).

Browsers log in on /login and get a signed cookie (stdlib HMAC, no server-side store). API clients may send
the same credentials as HTTP Basic instead (curl -u, scripts/run_case_orders.py). New routes are protected
without doing anything: the allowlist is the only way out.

Wrong passwords are limited per client address (`LoginThrottle`): after 5 failures, on the login page or as HTTP
Basic, that address may not try again for 15 minutes, even with the right password.
"""

import base64
import binascii
import hashlib
import hmac
import logging
import math
import secrets
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass
from urllib.parse import urlencode, urlsplit

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse, RedirectResponse, Response
from starlette.middleware.base import RequestResponseEndpoint
from starlette.routing import Match

from app.config import Settings

logger = logging.getLogger(__name__)

COOKIE_NAME = "session"
SESSION_SECONDS = 8 * 60 * 60
LOGIN_PATH = "/login"
# "/": the showroom is the public front page. /health: the Docker healthcheck has no login.
PUBLIC_PATHS = frozenset({"/", "/health", LOGIN_PATH, "/logout"})
PUBLIC_PREFIXES = ("/static/",)
MAX_FAILED_LOGINS = 5
LOCKOUT_SECONDS = 15 * 60
PUBLIC_ROUTE = "showroom_carrier"  # GET /{slug}, added on the app itself (home_controller.register_carrier_pages)
API_PREFIX = "/api/"


def _b64encode(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).decode().rstrip("=")


def _b64decode(text: str) -> bytes:
    return base64.urlsafe_b64decode(text + "=" * (-len(text) % 4))


@dataclass(frozen=True, slots=True)
class Auth:
    email: str
    password: str
    secret: bytes

    @classmethod
    def from_settings(cls, settings: Settings) -> "Auth":
        if settings.session_secret is not None:
            secret = settings.session_secret.get_secret_value().encode()
        else:
            logger.warning("SESSION_SECRET is not set: using a random key, so every restart logs everyone out")
            secret = secrets.token_bytes(32)
        return cls(settings.admin_email.strip().lower(), settings.admin_password.get_secret_value(), secret)

    def check(self, email: str, password: str) -> bool:
        """Constant-time comparison of both fields; the e-mail ignores case and surrounding spaces."""
        email_ok = secrets.compare_digest(email.strip().lower().encode(), self.email.encode())
        password_ok = secrets.compare_digest(password.encode(), self.password.encode())
        return email_ok & password_ok

    def issue(self, now: float | None = None) -> str:
        """Cookie value: base64(email|expiry).hmac. Changing the e-mail or the secret invalidates old cookies."""
        expires = int((time.time() if now is None else now) + SESSION_SECONDS)
        payload = _b64encode(f"{self.email}|{expires}".encode())
        return f"{payload}.{self._sign(payload)}"

    def is_valid(self, token: str | None, now: float | None = None) -> bool:
        if not token or token.count(".") != 1:
            return False
        payload, signature = token.split(".")
        if not secrets.compare_digest(signature.encode(), self._sign(payload).encode()):
            return False
        try:
            email, _, expires = _b64decode(payload).decode().rpartition("|")
            return email == self.email and int(expires) > (time.time() if now is None else now)
        except (binascii.Error, UnicodeDecodeError, ValueError):
            return False

    def basic_ok(self, header: str | None) -> bool:
        """`Authorization: Basic base64(email:password)` with the same account."""
        scheme, _, encoded = (header or "").partition(" ")
        if scheme.lower() != "basic" or not encoded:
            return False
        try:
            email, sep, password = base64.b64decode(encoded.strip(), validate=True).decode().partition(":")
        except (binascii.Error, UnicodeDecodeError):
            return False
        return bool(sep) and self.check(email, password)

    def _sign(self, payload: str) -> str:
        return _b64encode(hmac.new(self.secret, payload.encode(), hashlib.sha256).digest())


class LoginThrottle:
    """Failed logins per client address, in memory (one app process; a restart forgets them).

    Failures count within the lockout window; the one that reaches the limit locks the address for the whole window.
    A successful login clears the address. Old entries are dropped as they expire, so the memory stays bounded.
    """

    def __init__(
        self,
        max_failures: int = MAX_FAILED_LOGINS,
        lockout_seconds: float = LOCKOUT_SECONDS,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self.max_failures = max_failures
        self.lockout_seconds = lockout_seconds
        self._clock = clock
        self._failures: dict[str, list[float]] = {}
        self._locked_until: dict[str, float] = {}
        self._lock = threading.Lock()

    def retry_after(self, key: str) -> int:
        """Seconds until this address may try again; 0 when it is not locked."""
        with self._lock:
            return self._wait(key, self._clock())

    def failed(self, key: str) -> int:
        """Record a wrong password; returns the wait if this failure locked the address, else 0."""
        with self._lock:
            now = self._clock()
            self._forget_expired(now)
            recent = [t for t in self._failures.get(key, []) if now - t < self.lockout_seconds]
            recent.append(now)
            if len(recent) >= self.max_failures:
                self._failures.pop(key, None)
                self._locked_until[key] = now + self.lockout_seconds
                return self._wait(key, now)
            self._failures[key] = recent
            return 0

    def succeeded(self, key: str) -> None:
        with self._lock:
            self._failures.pop(key, None)
            self._locked_until.pop(key, None)

    def _wait(self, key: str, now: float) -> int:
        until = self._locked_until.get(key)
        return math.ceil(until - now) if until is not None and until > now else 0

    def _forget_expired(self, now: float) -> None:
        for key in [k for k, until in self._locked_until.items() if until <= now]:
            del self._locked_until[key]
        for key in [k for k, times in self._failures.items() if now - times[-1] >= self.lockout_seconds]:
            del self._failures[key]


def locked_message(seconds: int) -> str:
    minutes = max(1, math.ceil(seconds / 60))
    return (
        f"Giriş deneme sınırına ulaştınız ({MAX_FAILED_LOGINS} hatalı deneme). "
        f"Lütfen {minutes} dakika sonra tekrar deneyin."
    )


def client_key(request: Request) -> str:
    """The client address; behind Caddy, uvicorn's proxy headers make it the visitor's, not the proxy's."""
    return request.client.host if request.client else "unknown"


def is_public(path: str) -> bool:
    return path in PUBLIC_PATHS or path.startswith(PUBLIC_PREFIXES)


def is_public_route(request: Request) -> bool:
    """Whether the route that will handle this request is the public carrier page, by the router's own matching.

    Only top-level routes are looked at, in order: the first full match decides. A route reached through
    include_router never carries PUBLIC_ROUTE's name at this level, so it can only fail closed.
    """
    for route in request.app.router.routes:
        match, _ = route.matches(request.scope)
        if match is Match.FULL:
            return getattr(route, "name", None) == PUBLIC_ROUTE
    return False


def safe_next(value: str | None) -> str:
    """Only a path on this site: '/admin/quote?x=1' yes; '//evil.com', 'https://…', '/\\evil' no (open redirect)."""
    if not value or not value.startswith("/") or value.startswith(("//", "/\\")):
        return "/"
    if any(c == "\\" or ord(c) < 0x20 or ord(c) == 0x7F for c in value) or urlsplit(value).netloc:
        return "/"
    return "/" if urlsplit(value).path in (LOGIN_PATH, "/logout") else value


def login_url(next_path: str) -> str:
    target = safe_next(next_path)
    return LOGIN_PATH if target == "/" else f"{LOGIN_PATH}?{urlencode({'next': target})}"


def _refuse(request: Request) -> Response:
    """JSON for the API, HX-Redirect for HTMX swaps, a bare 401 for scripts' fetch(), a redirect for navigation."""
    if request.url.path.startswith(API_PREFIX):
        return JSONResponse(
            status_code=401,
            content={"error": "UNAUTHORIZED", "detail": "Log in on /login or send HTTP Basic credentials."},
            headers={"WWW-Authenticate": 'Basic realm="Carrier Selection"'},
        )
    if request.headers.get("HX-Request") == "true":
        # The swap target (#result, #editor) must not receive the login page: send the whole tab there.
        current = urlsplit(request.headers.get("HX-Current-URL", ""))
        page = current.path + (f"?{current.query}" if current.query else "")
        return Response(status_code=401, headers={"HX-Redirect": login_url(page)})
    if request.headers.get("Sec-Fetch-Mode", "navigate") != "navigate":
        # A browser fetch() (city suggestions) would follow a redirect and insert the login page into the list.
        return Response("Login required", status_code=401, media_type="text/plain")
    query = request.url.query
    return RedirectResponse(login_url(request.url.path + (f"?{query}" if query else "")), status_code=303)


def _too_many_attempts(seconds: int) -> JSONResponse:
    return JSONResponse(
        status_code=429,
        content={"error": "TOO_MANY_LOGIN_ATTEMPTS", "detail": locked_message(seconds)},
        headers={"Retry-After": str(seconds)},
    )


def install_auth(app: FastAPI, auth: Auth) -> None:
    app.state.auth = auth
    app.state.login_throttle = LoginThrottle()

    @app.middleware("http")
    async def require_login(request: Request, call_next: RequestResponseEndpoint) -> Response:
        path = request.url.path
        if is_public(path) or auth.is_valid(request.cookies.get(COOKIE_NAME)):
            return await call_next(request)
        header = request.headers.get("Authorization")
        if path.startswith(API_PREFIX) and header:
            # HTTP Basic is a password attempt too: the same limit as the login page, so it is no way around it.
            throttle = get_throttle(request)
            key = client_key(request)
            if wait := throttle.retry_after(key):
                return _too_many_attempts(wait)
            if auth.basic_ok(header):
                throttle.succeeded(key)
                return await call_next(request)
            if wait := throttle.failed(key):
                return _too_many_attempts(wait)
        if is_public_route(request):
            return await call_next(request)
        return _refuse(request)


def get_auth(request: Request) -> Auth:
    auth: Auth = request.app.state.auth
    return auth


def get_throttle(request: Request) -> LoginThrottle:
    throttle: LoginThrottle = request.app.state.login_throttle
    return throttle


def is_logged_in(request: Request) -> bool:
    """For pages that render differently while logged out (the public home page, the shared top bar)."""
    return get_auth(request).is_valid(request.cookies.get(COOKIE_NAME))
