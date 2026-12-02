"""Per-account "always mask" words: masking, restoration, isolation, storage, validation.

Offline: mock broker, temporary SQLite, intercepted provider input. Terms are invented.
"""

from __future__ import annotations

import asyncio
import sys
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from pathlib import Path

import httpx
import pytest

from backend.api.main import create_app
from backend.broker.orchestrator import ChatOrchestrator, build_mock_broker
from backend.privacy.custom_terms import CustomTermAnalyzer, CustomTermError, normalise_terms
from backend.privacy.sanitizer import Sanitizer
from backend.storage.connection import LocalDatabase

pytestmark = pytest.mark.real_auth
TOKEN = "synthetic-local-write-" + "m" * 40
ENV = {"MOCK_MODE": "1", "LOCAL_WRITE_TOKEN": TOKEN}
PASSWORD = "synthetic-password-1"


class _Nothing:
    version = "nothing-v1"

    def analyze(self, text: str) -> tuple[()]:
        return ()


def _capture(broker: ChatOrchestrator) -> list[str]:
    seen: list[str] = []
    provider = broker.dispatcher._providers["mock-general"]
    original = provider.generate

    async def spy(payload: object, model_id: str, *args: object) -> object:
        seen.append(payload.text)  # type: ignore[attr-defined]
        return await original(payload, model_id, *args)  # type: ignore[arg-type]

    provider.generate = spy  # type: ignore[method-assign]
    return seen


@asynccontextmanager
async def _accounts(
    tmp_path: Path,
) -> AsyncIterator[tuple[ChatOrchestrator, LocalDatabase, httpx.AsyncClient, httpx.AsyncClient]]:
    database = LocalDatabase(tmp_path / "var")
    database.migrate()
    broker = build_mock_broker()
    app = create_app(broker=broker, environment=ENV, db=database)

    def client() -> httpx.AsyncClient:
        return httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app, client=("127.0.0.1", 1)),
            base_url="http://127.0.0.1:8000",
            headers={"X-Local-Token": TOKEN},
        )

    async with app.router.lifespan_context(app), client() as owner, client() as guest:
        await owner.post("/api/auth/register", json={"username": "owner", "password": PASSWORD})
        await owner.post("/api/auth/login", json={"username": "owner", "password": PASSWORD})
        await owner.post("/api/auth/register", json={"username": "guest", "password": PASSWORD})
        await guest.post("/api/auth/login", json={"username": "guest", "password": PASSWORD})
        yield broker, database, owner, guest


def test_terms_are_masked_before_the_model_and_restored_after(tmp_path: Path) -> None:
    async def scenario() -> None:
        async with _accounts(tmp_path) as (broker, _, owner, guest):
            seen = _capture(broker)
            saved = await owner.put(
                "/api/privacy/terms", json={"terms": ["Zelphora", "  Project   Nightjar "]}
            )
            assert saved.json()["terms"] == ["Zelphora", "Project Nightjar"]
            reply = await owner.post(
                "/api/chat",
                json={"prompt": "Tell zelphora about project nightjar and Zelphoran tea"},
            )
            body = reply.json()
            sent = seen[-1]
            assert "zelphora " not in sent.lower().replace("zelphoran", "")
            assert "nightjar" not in sent.lower()
            assert "Zelphoran" in sent  # whole words only
            assert "CUSTOM_TERM" in sent
            assert {"entity_type": "CUSTOM_TERM", "count": 2} in body["privacy_counts"]
            assert body["restored"] is True and "zelphora" in body["answer"].lower()
            # Another account's list does not apply to the guest.
            await guest.post("/api/chat", json={"prompt": "Tell zelphora hello"})
            assert "zelphora" in seen[-1].lower()

    asyncio.run(scenario())


def test_terms_never_reach_cloud_preview_or_telemetry(tmp_path: Path) -> None:
    async def scenario() -> None:
        async with _accounts(tmp_path) as (_, database, owner, _guest):
            await owner.put("/api/privacy/terms", json={"terms": ["Zelphora"]})
            await owner.put("/api/preferences", json={"persistent_analytics_enabled": True})
            await owner.post("/api/chat", json={"prompt": "Ask about Zelphora"})
            # ask-before-cloud after a local structural failure shows the preview.
            proposal = await owner.post(
                "/api/chat",
                json={
                    "prompt": "Return JSON about Zelphora",
                    "mode": "ask_before_cloud",
                    "constraints": {"response_format": "json", "required_fields": ["missing"]},
                },
            )
            if proposal.status_code == 202:
                assert "Zelphora" not in proposal.json()["sanitized_preview"]
            with database.connect() as connection:
                dump = "\n".join(str(row) for row in connection.execute("SELECT * FROM telemetry"))
                blob = connection.execute("SELECT terms_blob FROM user_mask_terms").fetchone()
            assert "Zelphora" not in dump
            if sys.platform == "win32":
                assert blob is not None and b"Zelphora" not in bytes(blob[0])

    asyncio.run(scenario())


def test_term_list_is_per_account_and_validated(tmp_path: Path) -> None:
    async def scenario() -> None:
        async with _accounts(tmp_path) as (_, _, owner, guest):
            await owner.put("/api/privacy/terms", json={"terms": ["Zelphora"]})
            assert (await guest.get("/api/privacy/terms")).json()["terms"] == []
            bad = await owner.put("/api/privacy/terms", json={"terms": ["x"]})
            assert bad.status_code == 422 and "\"x\"" not in bad.text
            assert (await owner.get("/api/privacy/terms")).json()["terms"] == ["Zelphora"]
            cleared = await owner.put("/api/privacy/terms", json={"terms": []})
            assert cleared.json()["terms"] == []
            anonymous = httpx.AsyncClient(
                transport=owner._transport, base_url="http://127.0.0.1:8000"
            )
            async with anonymous:
                assert (await anonymous.get("/api/privacy/terms")).status_code == 401

    asyncio.run(scenario())


def test_matcher_boundaries_and_validation() -> None:
    analyzer = CustomTermAnalyzer(_Nothing(), ("Ann", "Acme Corp", "C++ Team"))
    text = "Ann met acme  corp's C++ team; Annual report by Joann."
    spans = [text[s.start : s.end] for s in analyzer.analyze(text)]
    assert spans == ["Ann", "acme  corp", "C++ team"]
    result = Sanitizer(analyzer).sanitize(__import__("uuid").uuid4(), text)
    assert "Annual" in result.payload.text and "Joann" in result.payload.text
    assert "Ann " not in result.payload.text
    assert normalise_terms(["a b", "A  B", " "]) == ("a b",)
    for bad in (["x"], ["\x00bad"], ["!!!"], ["y" * 101], ["ok"] * 201):
        with pytest.raises(CustomTermError):
            normalise_terms(bad)
    assert "Ann" not in repr(analyzer)
