"""Shared fixtures.

Most route tests predate accounts and exercise broker behaviour, not login.
They run as one synthetic signed-in user through FastAPI's dependency override,
so the session check itself is not weakened in the application. Tests marked
``real_auth`` opt out and exercise real registration, cookies and expiry.
"""

from __future__ import annotations

from collections.abc import Iterator
from uuid import UUID

import pytest

import backend.api.main as api_main
from backend.api.routes import _require_session
from backend.storage.auth import SessionRecord

SYNTHETIC_SESSION = SessionRecord(
    session_id=UUID("00000000-0000-4000-8000-0000000000a1"),
    user_id=UUID("00000000-0000-4000-8000-0000000000b2"),
    username="synthetic-user",
    expires_at=4_102_444_800.0,
)


@pytest.fixture(autouse=True)
def _never_touch_the_real_database(
    tmp_path_factory: pytest.TempPathFactory, monkeypatch: pytest.MonkeyPatch
) -> None:
    """create_app() without a db would open var/broker.sqlite3; use a temp one."""
    from backend.storage.connection import LocalDatabase

    root = tmp_path_factory.mktemp("var")
    original = LocalDatabase.__init__

    def init(self: LocalDatabase, var_root: object = None, *args: object, **kwargs: object) -> None:
        original(self, var_root if var_root is not None else root, *args, **kwargs)  # type: ignore[arg-type]

    monkeypatch.setattr(LocalDatabase, "__init__", init)


@pytest.fixture(autouse=True)
def _signed_in_by_default(
    request: pytest.FixtureRequest, monkeypatch: pytest.MonkeyPatch
) -> Iterator[None]:
    if request.node.get_closest_marker("real_auth") is not None:
        yield
        return
    original = api_main.create_app

    def create_app(*args: object, **kwargs: object):  # type: ignore[no-untyped-def]
        app = original(*args, **kwargs)  # type: ignore[arg-type]
        app.dependency_overrides[_require_session] = lambda: SYNTHETIC_SESSION
        return app

    monkeypatch.setattr(api_main, "create_app", create_app)
    # Test modules bind create_app at import time; patch their reference too.
    module = getattr(request, "module", None)
    if module is not None and getattr(module, "create_app", None) is original:
        monkeypatch.setattr(module, "create_app", create_app)
    yield
