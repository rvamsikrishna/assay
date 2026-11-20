"""Request checks (PLAN.md section 2, "Local security").

Binding to 127.0.0.1 does not stop a web page in the user's browser from sending requests here.
So every request must carry an expected Host header (this blocks DNS rebinding), every API
request must carry the per-session token, and every state-changing request must also come from
an allowed Origin (this blocks cross-site requests).
"""

from __future__ import annotations

import hmac
from collections.abc import Awaitable, Callable
from dataclasses import dataclass

from starlette.requests import Request
from starlette.responses import JSONResponse, PlainTextResponse, Response

TOKEN_HEADER = "x-assay-token"  # noqa: S105 - a header name, not a credential
# Where `npm run dev` serves the frontend with hot reload; it forwards /api to this server.
DEV_SERVER_PORT = 5173
EVENTS_PATH = "/api/events"
_SAFE_METHODS = {"GET", "HEAD", "OPTIONS"}

CONTENT_SECURITY_POLICY = "; ".join(
    [
        "default-src 'self'",
        "script-src 'self'",
        "style-src 'self' 'unsafe-inline'",
        # Remote images are blocked: a prompt-injected answer must not leak data through an
        # image URL. data: covers inline icons only.
        "img-src 'self' data:",
        "font-src 'self'",
        "connect-src 'self'",
        "object-src 'none'",
        "base-uri 'none'",
        "frame-ancestors 'none'",
        "form-action 'self'",
    ]
)
SECURITY_HEADERS = {
    "Content-Security-Policy": CONTENT_SECURITY_POLICY,
    "X-Content-Type-Options": "nosniff",
    "Referrer-Policy": "no-referrer",
    "X-Frame-Options": "DENY",
    "Cross-Origin-Opener-Policy": "same-origin",
    "Cross-Origin-Resource-Policy": "same-origin",
}


@dataclass(frozen=True)
class SecurityConfig:
    token: str
    allowed_hosts: frozenset[str]
    allowed_origins: frozenset[str]

    @classmethod
    def for_port(cls, token: str, port: int, *, dev: bool = False) -> SecurityConfig:
        """Requests for this port; with `dev`, state changes may also come from the Vite dev server.

        The dev server's proxy rewrites Host to this port, so the Host check is unchanged; the
        browser still sends the dev server's Origin, which is the only thing `dev` allows.
        """
        hosts = frozenset({f"127.0.0.1:{port}", f"localhost:{port}"})
        origins = {f"http://{h}" for h in hosts}
        if dev:
            origins |= {
                f"http://127.0.0.1:{DEV_SERVER_PORT}",
                f"http://localhost:{DEV_SERVER_PORT}",
            }
        return cls(token, hosts, frozenset(origins))


def check_request(request: Request, config: SecurityConfig) -> Response | None:
    """A rejection response, or None when the request may proceed."""
    if request.headers.get("host", "") not in config.allowed_hosts:
        return PlainTextResponse("unexpected Host header", status_code=400)
    path = request.url.path
    if not path.startswith("/api/"):
        return None
    supplied = request.headers.get(TOKEN_HEADER)
    if supplied is None and path == EVENTS_PATH:
        # EventSource cannot send headers; the events stream is read-only.
        supplied = request.query_params.get("token")
    if supplied is None or not hmac.compare_digest(supplied.encode(), config.token.encode()):
        return JSONResponse({"detail": "missing or wrong session token"}, status_code=401)
    if (
        request.method not in _SAFE_METHODS
        and request.headers.get("origin") not in config.allowed_origins
    ):
        return JSONResponse({"detail": "cross-origin request refused"}, status_code=403)
    return None


def security_middleware(
    config: SecurityConfig,
) -> Callable[[Request, Callable[[Request], Awaitable[Response]]], Awaitable[Response]]:
    async def middleware(
        request: Request, call_next: Callable[[Request], Awaitable[Response]]
    ) -> Response:
        rejection = check_request(request, config)
        response = rejection if rejection is not None else await call_next(request)
        for name, value in SECURITY_HEADERS.items():
            response.headers.setdefault(name, value)
        if request.url.path.startswith("/api/"):
            response.headers["Cache-Control"] = "no-store"
        return response

    return middleware
