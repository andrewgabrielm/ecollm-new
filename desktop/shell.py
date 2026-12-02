"""Serve the built UI and the broker API from one loopback origin.

``/api/*`` goes to the unchanged broker app (with its host/origin/token
boundary). Like the Vite dev proxy, this layer adds the per-launch write token
only to same-origin requests; the token never appears in page assets, files or
the browser. Everything else is the static UI with a strict CSP.
"""

from __future__ import annotations

import threading
import time
from pathlib import Path

import uvicorn
from pydantic import SecretStr
from starlette.responses import FileResponse, PlainTextResponse
from starlette.staticfiles import StaticFiles
from starlette.types import ASGIApp, Receive, Scope, Send

from backend.api.main import create_app
from backend.api.security import ApiSettings
from backend.storage.connection import LocalDatabase

UI_CSP = (
    "default-src 'self'; script-src 'self'; style-src 'self' 'unsafe-inline'; "
    "img-src 'self' data:; font-src 'self' data:; connect-src 'self'; "
    "frame-ancestors 'none'; base-uri 'none'; form-action 'none'; object-src 'none'"
)
_SAFE_METHODS = {"GET", "HEAD", "OPTIONS"}


def _headers(scope: Scope) -> dict[bytes, list[bytes]]:
    found: dict[bytes, list[bytes]] = {}
    for name, value in scope.get("headers", []):
        found.setdefault(name.lower(), []).append(value)
    return found


class DesktopShell:
    def __init__(self, api: ASGIApp, *, port: int, token: str, dist: Path) -> None:
        self._api = api
        self._token = token.encode("ascii")
        self._host = f"127.0.0.1:{port}".encode("ascii")
        self._origin = f"http://127.0.0.1:{port}".encode("ascii")
        self._dist = dist
        self._static = StaticFiles(directory=dist, html=True)

    def _same_origin(self, scope: Scope) -> bool:
        headers = _headers(scope)
        hosts = headers.get(b"host", [])
        origins = headers.get(b"origin", [])
        write = scope.get("method", "") not in _SAFE_METHODS
        fetch_site = headers.get(b"sec-fetch-site", [b""])[0]
        return (
            hosts == [self._host]
            and len(origins) <= 1
            and (not origins or origins[0] == self._origin)
            and (not write or origins == [self._origin])
            and fetch_site != b"cross-site"
        )

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] == "lifespan":
            await self._api(scope, receive, send)
            return
        if scope["type"] != "http":
            return
        path: str = scope.get("path", "")
        if path == "/api" or path.startswith("/api/"):
            # Drop any caller-supplied token; add ours only for same-origin calls.
            kept = [(k, v) for k, v in scope.get("headers", []) if k.lower() != b"x-local-token"]
            if self._same_origin(scope):
                kept.append((b"x-local-token", self._token))
            await self._api({**scope, "headers": kept}, receive, send)
            return
        if scope.get("method") not in {"GET", "HEAD"} or not self._same_origin(scope):
            await PlainTextResponse("Not allowed.", status_code=403)(scope, receive, send)
            return

        async def secured(message: dict) -> None:  # type: ignore[type-arg]
            if message["type"] == "http.response.start":
                message["headers"] = [
                    *message.get("headers", []),
                    (b"content-security-policy", UI_CSP.encode("ascii")),
                    (b"x-content-type-options", b"nosniff"),
                    (b"referrer-policy", b"no-referrer"),
                    (b"cache-control", b"no-store"),
                ]
            await send(message)

        target = (self._dist / path.lstrip("/")).resolve()
        inside = self._dist.resolve() in target.parents or target == self._dist.resolve()
        if path not in {"", "/"} and not (inside and target.is_file()):
            # Single-page app: unknown paths get index.html.
            await FileResponse(self._dist / "index.html")(scope, receive, secured)
            return
        await self._static(scope, receive, secured)


def build_desktop_app(*, port: int, token: str, dist: Path) -> DesktopShell:
    settings = ApiSettings(port=port, write_token=SecretStr(token))
    database = LocalDatabase()
    database.migrate()
    api = create_app(settings=settings, db=database)
    return DesktopShell(api, port=port, token=token, dist=dist)


class _ThreadServer(uvicorn.Server):
    def install_signal_handlers(self) -> None:  # the window owns the main thread
        pass


def run_server(app: ASGIApp, port: int) -> tuple[uvicorn.Server, threading.Thread]:
    config = uvicorn.Config(
        app,
        host="127.0.0.1",
        port=port,
        workers=1,
        proxy_headers=False,
        access_log=False,
        log_level="warning",
        lifespan="on",
    )
    server = _ThreadServer(config)
    thread = threading.Thread(target=server.run, name="ecolm-server", daemon=True)
    thread.start()
    deadline = time.monotonic() + 180  # real mode may warm Presidio/spaCy first
    while not server.started and thread.is_alive() and time.monotonic() < deadline:
        time.sleep(0.1)
    return server, thread
