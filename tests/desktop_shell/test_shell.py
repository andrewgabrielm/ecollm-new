"""Desktop shell: same-origin token injection, static UI, data dir and import."""

from __future__ import annotations

import sqlite3
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from backend.paths import DEFAULT_DATA_DIR, DataDirError, data_root
from desktop.app import import_existing_data
from desktop.shell import DesktopShell, build_desktop_app

PORT = 8770
ORIGIN = f"http://127.0.0.1:{PORT}"
TOKEN = "t" * 40
CREDENTIALS = {"username": "desk-user", "password": "correct-horse-9"}


def _dist(tmp_path: Path) -> Path:
    dist = tmp_path / "dist"
    (dist / "assets").mkdir(parents=True)
    (dist / "index.html").write_text("<!doctype html><title>ecolm</title>", encoding="utf-8")
    (dist / "assets" / "app.js").write_text("console.log(1)", encoding="utf-8")
    return dist


def _client(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> TestClient:
    monkeypatch.setenv("MOCK_MODE", "1")
    app = build_desktop_app(port=PORT, token=TOKEN, dist=_dist(tmp_path))
    assert isinstance(app, DesktopShell)
    return TestClient(app, base_url=ORIGIN, client=("127.0.0.1", 50000))


def test_same_origin_write_gets_the_token(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    client = _client(tmp_path, monkeypatch)
    # Logout succeeds for anyone once past the write boundary.
    assert client.post("/api/auth/logout", json={}, headers={"Origin": ORIGIN}).status_code == 200
    assert client.post("/api/auth/logout", json={}).status_code == 403


def test_cross_origin_and_originless_writes_are_refused(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    client = _client(tmp_path, monkeypatch)
    assert client.post("/api/auth/login", json=CREDENTIALS).status_code == 403
    evil = client.post("/api/auth/login", json=CREDENTIALS, headers={"Origin": "http://evil.test"})
    assert evil.status_code == 403
    cross = client.post(
        "/api/auth/login",
        json=CREDENTIALS,
        headers={"Origin": ORIGIN, "Sec-Fetch-Site": "cross-site"},
    )
    assert cross.status_code == 403


def test_caller_supplied_token_is_ignored(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    client = _client(tmp_path, monkeypatch)
    forged = client.post(
        "/api/auth/login",
        json=CREDENTIALS,
        headers={"Origin": "http://evil.test", "X-Local-Token": TOKEN},
    )
    assert forged.status_code == 403


def test_static_ui_has_csp_and_spa_fallback(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    client = _client(tmp_path, monkeypatch)
    index = client.get("/")
    assert index.status_code == 200
    assert "default-src 'self'" in index.headers["content-security-policy"]
    assert TOKEN not in index.text
    assert client.get("/assets/app.js").text == "console.log(1)"
    assert "<title>ecolm</title>" in client.get("/some/route").text
    assert client.post("/", headers={"Origin": ORIGIN}).status_code == 403


def test_wrong_host_is_refused(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    client = _client(tmp_path, monkeypatch)
    assert client.get("/", headers={"Host": "evil.test"}).status_code == 403


def test_data_root_defaults_to_var_and_validates_override(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("ECOLM_DATA_DIR", raising=False)
    assert data_root() == DEFAULT_DATA_DIR
    monkeypatch.setenv("ECOLM_DATA_DIR", "relative/path")
    with pytest.raises(DataDirError):
        data_root()


def test_import_copies_once_and_leaves_source(tmp_path: Path) -> None:
    source = tmp_path / "var"
    source.mkdir()
    connection = sqlite3.connect(source / "broker.sqlite3")
    with connection:
        connection.execute("CREATE TABLE marker (value TEXT)")
        connection.execute("INSERT INTO marker VALUES ('synthetic')")
    connection.close()
    target = tmp_path / "appdata"
    assert import_existing_data(source, target) is True
    copied = sqlite3.connect(target / "broker.sqlite3")
    try:
        assert copied.execute("SELECT value FROM marker").fetchone() == ("synthetic",)
    finally:
        copied.close()
    assert (source / "broker.sqlite3").is_file()
    assert import_existing_data(source, target) is False  # never overwrites
