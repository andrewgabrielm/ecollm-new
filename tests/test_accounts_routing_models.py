"""Accounts/session state, per-user isolation, cloud selection, switching and model routes.

All offline: in-process ASGI, mock broker, temporary SQLite, intercepted HTTP and
a fake runtime control. No listener, inference, download or real endpoint.
"""

from __future__ import annotations

import asyncio
import json
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from pathlib import Path

import httpx
import pytest

from backend.api.main import create_app
from backend.broker.local_runtime import LocalResourceMonitor
from backend.broker.orchestrator import ChatOrchestrator, build_mock_broker
from backend.config.loader import load_catalog
from backend.model_management.hardware import GIB, HardwareReport
from backend.model_management.registry import (
    HardwareContext,
    ModelRegistry,
    RuntimeInventory,
    RuntimeObservation,
)
from backend.model_management.runtime_report import RuntimeReport
from backend.providers.cloud_openai_compat import CloudDestination, CloudProvider
from backend.storage.connection import LocalDatabase

TOKEN = "synthetic-local-write-" + "y" * 40
ENV = {"MOCK_MODE": "1", "LOCAL_WRITE_TOKEN": TOKEN}
PASSWORD = "synthetic-password-1"


@asynccontextmanager
async def _app(
    tmp_path: Path, broker: ChatOrchestrator | None = None
) -> AsyncIterator[tuple[ChatOrchestrator, object]]:
    database = LocalDatabase(tmp_path / "var")
    database.migrate()
    active = broker or build_mock_broker()
    app = create_app(broker=active, environment=ENV, db=database)
    async with app.router.lifespan_context(app):
        yield active, app


def _client(app: object) -> httpx.AsyncClient:
    return httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app, client=("127.0.0.1", 123)),  # type: ignore[arg-type]
        base_url="http://127.0.0.1:8000",
        headers={"X-Local-Token": TOKEN},
    )


async def _sign_in(
    http: httpx.AsyncClient, username: str, owner: httpx.AsyncClient | None = None
) -> None:
    # The first account registers itself; later ones are created by the owner.
    account = {"username": username, "password": PASSWORD}
    await (owner or http).post("/api/auth/register", json=account)
    assert (await http.post("/api/auth/login", json=account)).status_code == 200


@pytest.mark.real_auth
def test_protected_routes_reject_anonymous_requests(tmp_path: Path) -> None:
    async def scenario() -> None:
        async with _app(tmp_path) as (_, app), _client(app) as http:
            for method, path, body in (
                ("POST", "/api/chat", {"prompt": "synthetic"}),
                ("PUT", "/api/preferences", {"exact_cache_enabled": True}),
                ("GET", "/api/conversations", None),
                ("GET", "/api/conversations/22222222-2222-4222-8222-222222222222", None),
                ("PUT", "/api/auth/state", {"mode": "cloud_only"}),
                ("PUT", "/api/cloud/x/key", {"api_key": "synthetic"}),
                ("GET", "/api/models", None),
            ):
                response = await http.request(method, path, json=body)
                assert response.status_code == 401, path

    asyncio.run(scenario())


@pytest.mark.real_auth
def test_workspace_state_survives_logout_and_is_per_user(tmp_path: Path) -> None:
    state = {
        "mode": "ask_before_cloud",
        "sensitivity_scope": "non_sensitive",
        "task_hint": "code",
        "last_conversation_id": "11111111-1111-4111-8111-111111111111",
    }

    async def scenario() -> None:
        async with _app(tmp_path) as (_, app), _client(app) as alice, _client(app) as bob:
            await _sign_in(alice, "alice")
            await _sign_in(bob, "bob", owner=alice)
            assert (await alice.put("/api/auth/state", json=state)).status_code == 200
            await alice.post("/api/auth/logout", json={})
            assert (await alice.get("/api/auth/me")).json()["authenticated"] is False
            assert (await alice.get("/api/auth/state")).status_code == 401
            await alice.post("/api/auth/login", json={"username": "alice", "password": PASSWORD})
            assert (await alice.get("/api/auth/state")).json() == state
            assert (await bob.get("/api/auth/state")).json()["mode"] == "local_only"
            extra = await alice.put("/api/auth/state", json={**state, "prompt": "synthetic"})
            assert extra.status_code in {400, 422}

    asyncio.run(scenario())


@pytest.mark.real_auth
def test_saved_conversations_are_isolated_per_account(tmp_path: Path) -> None:
    conversation = "22222222-2222-4222-8222-222222222222"

    async def scenario() -> None:
        async with _app(tmp_path) as (_, app), _client(app) as alice, _client(app) as bob:
            await _sign_in(alice, "alice")
            await _sign_in(bob, "bob", owner=alice)
            await alice.put("/api/preferences", json={"workload_persistence_enabled": True})
            saved = await alice.put(
                "/api/conversations",
                json={
                    "id": conversation,
                    "messages": [{"role": "user", "content": "synthetic alice text"}],
                },
            )
            assert len(saved.json()["conversations"]) == 1
            assert (await bob.get("/api/conversations")).json()["conversations"] == []
            detail = await bob.get(f"/api/conversations/{conversation}")
            assert detail.json()["messages"] == []
            await bob.put(
                "/api/conversations",
                json={
                    "id": conversation,
                    "messages": [{"role": "user", "content": "synthetic overwrite"}],
                },
            )
            assert (await bob.delete(f"/api/conversations/{conversation}")).json()["deleted"] == 0
            assert (await bob.delete("/api/conversations")).json()["deleted"] == 0
            mine = (await alice.get(f"/api/conversations/{conversation}")).json()
            assert mine["messages"][0]["content"] == "synthetic alice text"

    asyncio.run(scenario())


def _fake_cloud(calls: list[str]) -> httpx.MockTransport:
    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(request.url.host or "")
        body = json.loads(request.content)
        return httpx.Response(
            200,
            json={
                "model": body["model"] + "-2026-01-01",
                "choices": [{"message": {"content": "Synthetic cloud"}, "finish_reason": "stop"}],
            },
        )

    return httpx.MockTransport(handler)


def _keyed(model_id: str, runtime_model: str | None, calls: list[str]) -> CloudProvider:
    provider = CloudProvider(
        CloudDestination(
            endpoint=f"https://{model_id}.example.invalid/v1/chat/completions",
            model_id=model_id,
            model_version="synthetic-v1",
            runtime_model=runtime_model,
        ),
        environment={},
        transport=_fake_cloud(calls),
    )
    provider.set_api_key("synthetic-key")
    return provider


def test_cloud_routes_to_the_ready_provider_not_mock_or_model_less(tmp_path: Path) -> None:
    calls: list[str] = []

    async def scenario() -> None:
        broker = build_mock_broker()
        broker.dispatcher.register("no-model", _keyed("no-model", None, calls))
        broker.dispatcher.register("ready", _keyed("ready", "synthetic-model", calls))
        assert broker._cloud_model_id == "ready"
        async with _app(tmp_path, broker) as (_, app), _client(app) as http:
            response = await http.post(
                "/api/chat", json={"prompt": "Synthetic question", "mode": "cloud_only"}
            )
            assert response.status_code == 200
            assert response.json()["model_id"] == "ready"
            assert response.json()["answer"] == "Synthetic cloud"
        assert calls == ["ready.example.invalid"]

    asyncio.run(scenario())


def test_unusable_cloud_reports_unavailable_without_dispatch(tmp_path: Path) -> None:
    calls: list[str] = []

    async def scenario() -> None:
        broker = build_mock_broker()
        broker.dispatcher.unregister("mock-cloud")
        provider = _keyed("no-model", None, calls)
        broker.dispatcher.register("no-model", provider)
        async with _app(tmp_path, broker) as (_, app), _client(app) as http:
            response = await http.post(
                "/api/chat", json={"prompt": "Synthetic question", "mode": "cloud_only"}
            )
            assert response.json()["error_code"] == "unavailable"
        assert calls == []

    asyncio.run(scenario())


class _FakeControl:
    """Invented runtime metadata: model A resident, capacity for one model."""

    def __init__(self, tags: tuple[str, str], digests: tuple[str, str]) -> None:
        self.tags = tags
        self.digests = dict(zip(tags, digests, strict=True))
        self.resident = {tags[0]}
        self.unloaded: list[str] = []

    async def observe(self) -> RuntimeReport:
        models = tuple(
            RuntimeObservation(
                runtime_tag=tag,
                digest=self.digests[tag],
                resident=tag in self.resident,
                healthy=True,
            )
            for tag in self.tags
        )
        return RuntimeReport(
            available=True,
            version="0.12.0",
            reason="available",
            inventory=RuntimeInventory(models=models),
            installed_count=2,
            resident_count=len(self.resident),
            resident_bytes=2 * GIB * len(self.resident),
        )

    async def unload(self, tag: str) -> bool:
        self.unloaded.append(tag)
        self.resident.discard(tag)
        return True

    async def aclose(self) -> None:
        return None


@pytest.mark.parametrize("available_gib", [4.5, 0.5])
def test_switching_unloads_idle_catalog_model_only_when_memory_is_normal(
    available_gib: float,
) -> None:
    async def scenario() -> None:
        catalog = load_catalog()
        first = next(m for m in catalog.models if m.id == "qwen25-1-5b")
        second = next(m for m in catalog.models if m.id == "qwen25-coder-1-5b")
        # Invented observation: 5 GiB total leaves room for exactly one 2 GiB model.
        hardware = HardwareReport(
            evidence="observed",
            architecture="x86_64",
            context=HardwareContext(platform="windows-x86_64", ram_bytes=5 * GIB, cpu_threads=8),
            available_ram_bytes=int(available_gib * GIB),
        )
        control = _FakeControl(
            (first.runtime_tag, second.runtime_tag),
            (first.pinned_digest or "", second.pinned_digest or ""),
        )
        registry = ModelRegistry(catalog, hardware=hardware.context)
        report = await control.observe()
        registry.reconcile(report.inventory)
        monitor = LocalResourceMonitor(
            control, registry, catalog, lambda: hardware, hardware, report
        )
        monitor.release = control.unload
        permitted = await monitor.permitted(second.id)
        if available_gib > 1:
            assert permitted and control.unloaded == [first.runtime_tag]
        else:
            assert not permitted and control.unloaded == []

    asyncio.run(scenario())


def test_models_overview_and_mock_install_refusal(tmp_path: Path) -> None:
    async def scenario() -> None:
        async with _app(tmp_path) as (_, app), _client(app) as http:
            overview = await http.get("/api/models")
            assert overview.status_code == 200 and overview.json()["mode"] == "mock"
            plan = await http.post("/api/models/mock-third/plan", json={})
            assert plan.status_code == 409
            assert plan.json()["error"] == "real_runtime_required"
            install = await http.post(
                "/api/models/mock-third/install", json={"approval_digest": "a" * 64}
            )
            assert install.json()["error"] == "real_runtime_required"
            bad = await http.post("/api/models/..%2F/plan", json={})
            assert bad.status_code in {400, 404, 422}

    asyncio.run(scenario())
