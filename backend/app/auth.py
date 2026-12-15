"""Access token for the API.

Every `/api/` route except the public ones below needs the planner's access token, sent
as `Authorization: Bearer <token>` or as the cookie the browser gets by opening the app
once with `?token=<token>`. Anyone who can reach the port could otherwise read, replace
or wipe the library and keep the renderer busy.

The token comes from `PLANNER_ACCESS_TOKEN`, or is generated on first start and kept in
`<DATA_DIR>/access-token` so it survives restarts with the library.
"""
from __future__ import annotations

import hmac
import logging
import os
import secrets
import threading
from http.cookies import SimpleCookie
from pathlib import Path
from urllib.parse import parse_qsl, urlencode

from starlette.datastructures import Headers
from starlette.responses import JSONResponse, RedirectResponse
from starlette.types import ASGIApp, Receive, Scope, Send

from . import store

log = logging.getLogger("cullenect")

TOKEN_ENV = "PLANNER_ACCESS_TOKEN"
COOKIE = "planner_token"
TOKEN_FILE = "access-token"

# Option lists and API docs only: nothing here reads the library, writes data or renders.
PUBLIC_PATHS = frozenset({"/api/meta", "/api/docs", "/api/docs/oauth2-redirect",
                          "/api/openapi.json"})

_lock = threading.Lock()
_cached: str | None = None


def token_path() -> Path:
    return store.DATA_DIR / TOKEN_FILE


def access_token() -> str:
    global _cached
    configured = os.environ.get(TOKEN_ENV, "").strip()
    if configured:
        return configured
    with _lock:
        if _cached:
            return _cached
        path = token_path()
        try:
            _cached = path.read_text().strip() or None
        except FileNotFoundError:
            _cached = None
        if not _cached:
            path.parent.mkdir(parents=True, exist_ok=True)
            _cached = secrets.token_urlsafe(32)
            fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
            with os.fdopen(fd, "w") as fh:
                fh.write(_cached + "\n")
            log.info("generated a new access token in %s", path)
        return _cached


def _valid(candidate: str | None) -> bool:
    if not candidate:
        return False
    return hmac.compare_digest(candidate.encode(), access_token().encode())


def _presented(headers: Headers) -> str | None:
    scheme, _, value = headers.get("authorization", "").partition(" ")
    if scheme.lower() == "bearer" and value.strip():
        return value.strip()
    cookie = SimpleCookie()
    try:
        cookie.load(headers.get("cookie", ""))
    except Exception:
        return None
    morsel = cookie.get(COOKIE)
    return morsel.value if morsel else None


def _route_path(scope: Scope) -> str:
    path: str = scope.get("path", "")
    root = scope.get("root_path", "")
    if root and path.startswith(root):
        path = path[len(root):] or "/"
    return path


def _is_api(path: str) -> bool:
    return path == "/api" or path.startswith("/api/")


class AccessTokenMiddleware:
    """Refuses API requests without the token before any route runs."""

    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] not in ("http", "websocket"):
            await self.app(scope, receive, send)
            return
        path = _route_path(scope)
        headers = Headers(scope=scope)

        if _is_api(path):
            if path not in PUBLIC_PATHS and not _valid(_presented(headers)):
                if scope["type"] == "websocket":
                    await send({"type": "websocket.close", "code": 1008})
                    return
                response = JSONResponse(
                    {"detail": "access token required — open the planner once with "
                               "?token=<access token>, or send Authorization: Bearer"},
                    status_code=401, headers={"WWW-Authenticate": "Bearer"})
                await response(scope, receive, send)
                return
        elif scope["type"] == "http" and scope.get("method") == "GET":
            query = parse_qsl(scope.get("query_string", b"").decode("latin-1"),
                              keep_blank_values=True)
            supplied = [v for k, v in query if k == "token"]
            if supplied and _valid(supplied[-1]):
                rest = urlencode([(k, v) for k, v in query if k != "token"])
                response = RedirectResponse(scope.get("root_path", "") + path
                                            + (f"?{rest}" if rest else ""), status_code=303)
                response.set_cookie(COOKIE, supplied[-1], max_age=365 * 24 * 3600,
                                    path="/", httponly=True, samesite="strict")
                await response(scope, receive, send)
                return

        await self.app(scope, receive, send)
