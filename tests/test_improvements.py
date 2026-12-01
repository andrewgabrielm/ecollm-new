"""Queueing/cancel, cloud setup & routing, per-account data, owner accounts, models, IP filter.

Offline only: in-process ASGI, mock broker, temporary SQLite, intercepted HTTP.
"""

from __future__ import annotations

import asyncio
import json
import sys
import time
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from pathlib import Path

import httpx
import pytest

from backend.api.main import create_app
from backend.broker.orchestrator import ChatOrchestrator, build_mock_broker
from backend.model_management.candidates import (
    LicenseApprovals,
    effective_catalog,
    load_candidates,
)
from backend.model_management.initial_install import trusted_manifest
from backend.privacy.analyzer import plausible_ip_address
from backend.providers.cloud_openai_compat import CloudDestination, CloudProvider
from backend.storage.connection import LocalDatabase

pytestmark = pytest.mark.real_auth
TOKEN = "synthetic-local-write-" + "z" * 40
ENV = {"MOCK_MODE": "1", "LOCAL_WRITE_TOKEN": TOKEN}
PASSWORD = "synthetic-password-1"


class FakeCloud:
    def __init__(self) -> None:
        self.calls: list[str] = []
        self.failing: set[str] = set()

    def transport(self) -> httpx.MockTransport:
        def handle(request: httpx.Request) -> httpx.Response:
            host = request.url.host or ""
            self.calls.append(host)
            if request.method == "GET":
                return httpx.Response(200, json={"data": [{"id": "m1"}, {"id": "m2"}]})
            if host in self.failing:
                return httpx.Response(503, json={})
            body = json.loads(request.content)
            return httpx.Response(
                200,
                json={
                    "model": body["model"],
                    "choices": [{"message": {"content": "Synthetic cloud"}, "finish_reason": "stop"}],
                },
            )

        return httpx.MockTransport(handle)


def _provider(model_id: str, cloud: FakeCloud) -> CloudProvider:
    return CloudProvider(
        CloudDestination(
            endpoint=f"https://{model_id}.example.invalid/v1/chat/completions",
            health_endpoint=f"https://{model_id}.example.invalid/v1/models",
            model_id=model_id,
            model_version="synthetic-v1",
        ),
        environment={},
        transport=cloud.transport(),
    )


@asynccontextmanager
async def _app(
    tmp_path: Path, broker: ChatOrchestrator
) -> AsyncIterator[tuple[object, LocalDatabase]]:
    database = LocalDatabase(tmp_path / "var")
    database.migrate()
    app = create_app(broker=broker, environment=ENV, db=database)
    async with app.router.lifespan_context(app):
        yield app, database


def _client(app: object) -> httpx.AsyncClient:
    return httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app, client=("127.0.0.1", 123)),  # type: ignore[arg-type]
        base_url="http://127.0.0.1:8000",
        headers={"X-Local-Token": TOKEN},
        timeout=60,
    )


@asynccontextmanager
async def _owner_and_guest(
    app: object,
) -> AsyncIterator[tuple[httpx.AsyncClient, httpx.AsyncClient]]:
    async with _client(app) as owner, _client(app) as guest:
        await owner.post("/api/auth/register", json={"username": "owner", "password": PASSWORD})
        await owner.post("/api/auth/login", json={"username": "owner", "password": PASSWORD})
        await owner.post("/api/auth/register", json={"username": "guest", "password": PASSWORD})
        await guest.post("/api/auth/login", json={"username": "guest", "password": PASSWORD})
        yield owner, guest


def test_owner_registration_and_login_lockout(tmp_path: Path) -> None:
    async def scenario() -> None:
        async with _app(tmp_path, build_mock_broker()) as (app, _), _client(app) as stranger:
            assert (await stranger.get("/api/auth/status")).json()["registration_open"] is True
            async with _owner_and_guest(app) as (owner, guest):
                assert (await owner.get("/api/auth/me")).json()["is_owner"] is True
                assert (await guest.get("/api/auth/me")).json()["is_owner"] is False
                assert (await stranger.get("/api/auth/status")).json()["registration_open"] is False
                intruder = {"username": "intruder", "password": PASSWORD}
                assert (await stranger.post("/api/auth/register", json=intruder)).status_code == 403
                assert (await guest.post("/api/auth/register", json=intruder)).status_code == 403
                codes = [
                    (
                        await stranger.post(
                            "/api/auth/login", json={"username": "guest", "password": f"bad-{n}-pw"}
                        )
                    ).status_code
                    for n in range(6)
                ]
                assert codes[-1] == 429
                good = {"username": "guest", "password": PASSWORD}
                assert (await stranger.post("/api/auth/login", json=good)).status_code == 429

    asyncio.run(scenario())


def test_preferences_analytics_and_saving_are_per_account(tmp_path: Path) -> None:
    async def scenario() -> None:
        async with _app(tmp_path, build_mock_broker()) as (app, database):
            async with _owner_and_guest(app) as (owner, guest):
                await owner.put(
                    "/api/preferences",
                    json={"persistent_analytics_enabled": True, "workload_persistence_enabled": True},
                )
                guest_prefs = (await guest.get("/api/preferences")).json()
                assert guest_prefs["persistent_analytics_enabled"] is False
                assert guest_prefs["local_learning_enabled"] is False
                await owner.post("/api/chat", json={"prompt": "What is a cat?"})
                assert (await owner.get("/api/telemetry")).json()["sample_count"] == 1
                assert (await guest.get("/api/telemetry")).json()["sample_count"] == 0
                await owner.put(
                    "/api/conversations",
                    json={
                        "id": "44444444-4444-4444-8444-444444444444",
                        "messages": [{"role": "user", "content": "synthetic owner text"}],
                    },
                )
                await guest.put("/api/preferences", json={"workload_persistence_enabled": False})
                kept = (await owner.get("/api/conversations")).json()["conversations"]
                assert len(kept) == 1
                with database.write() as connection:
                    connection.execute(
                        "INSERT INTO conversations (id, title, created_at, updated_at, user_id) "
                        "VALUES ('55555555-5555-4555-8555-555555555555', 'old', 1, 1, NULL)"
                    )
                assert (await guest.post("/api/conversations-unclaimed/claim", json={})).json()[
                    "count"
                ] == 0
                assert (await owner.get("/api/conversations-unclaimed")).json()["count"] == 1
                assert (await owner.post("/api/conversations-unclaimed/claim", json={})).json()[
                    "count"
                ] == 1

    asyncio.run(scenario())


def test_model_override_and_per_task_choice(tmp_path: Path) -> None:
    async def scenario() -> None:
        async with _app(tmp_path, build_mock_broker()) as (app, _):
            async with _owner_and_guest(app) as (owner, guest):
                chosen = await owner.post(
                    "/api/chat",
                    json={"prompt": "What is a cat?", "preferred_model_id": "mock-specialist"},
                )
                assert chosen.json()["model_id"] == "mock-specialist"
                unknown = await owner.post(
                    "/api/chat", json={"prompt": "What is a cat?", "preferred_model_id": "nope"}
                )
                assert unknown.json()["model_id"] == "mock-general"
                await owner.put(
                    "/api/preferences",
                    json={"task_models": [{"task": "qa", "model_id": "mock-specialist"}]},
                )
                pinned = await owner.post("/api/chat", json={"prompt": "What is a dog?"})
                assert pinned.json()["model_id"] == "mock-specialist"
                other = await guest.post("/api/chat", json={"prompt": "What is a dog?"})
                assert other.json()["model_id"] == "mock-general"

    asyncio.run(scenario())


@pytest.mark.skipif(sys.platform != "win32", reason="Key remembering uses Windows DPAPI")
def test_cloud_setup_remember_test_and_restore(tmp_path: Path) -> None:
    cloud = FakeCloud()

    async def scenario() -> None:
        broker = build_mock_broker()
        broker.dispatcher.unregister("mock-cloud")
        broker.dispatcher.register("alpha", _provider("alpha", cloud))
        async with _app(tmp_path, broker) as (app, database):
            async with _owner_and_guest(app) as (owner, guest):
                assert (await owner.post("/api/cloud/alpha/test", json={})).json()["problem"] == "no_key"
                await owner.put(
                    "/api/cloud/alpha/key", json={"api_key": "synthetic-alpha", "remember": True}
                )
                assert (await owner.post("/api/cloud/alpha/test", json={})).json()["problem"] == "no_model"
                await owner.put("/api/cloud/alpha/model", json={"runtime_model": "m1"})
                assert (await owner.post("/api/cloud/alpha/test", json={})).json()["ok"] is True
                row = (await owner.get("/api/cloud")).json()["destinations"][0]
                assert row["ready"] and row["active"] and row["key_remembered"]
                assert "synthetic-alpha" not in json.dumps(row)
            with database.connect() as connection:
                blob = connection.execute(
                    "SELECT key_blob FROM cloud_credentials WHERE model_id = 'alpha'"
                ).fetchone()[0]
            assert b"synthetic-alpha" not in bytes(blob)
        # A fresh process restores the chosen model and the remembered key.
        restarted = build_mock_broker()
        restarted.dispatcher.unregister("mock-cloud")
        restarted.dispatcher.register("alpha", _provider("alpha", cloud))
        app = create_app(broker=restarted, environment=ENV, db=database)
        async with app.router.lifespan_context(app):
            provider = restarted.cloud_providers()["alpha"]
            assert provider.runtime_model == "m1" and provider.key_source == "stored"
            assert restarted.cloud_ready()

    asyncio.run(scenario())


def test_cloud_preferred_tasks_failover_and_local_fallback(tmp_path: Path) -> None:
    cloud = FakeCloud()

    async def scenario() -> None:
        broker = build_mock_broker()
        broker.dispatcher.unregister("mock-cloud")
        for name in ("alpha", "beta"):
            provider = _provider(name, cloud)
            provider.set_api_key(f"synthetic-{name}")
            provider.set_runtime_model("m1")
            broker.dispatcher.register(name, provider)
        async with _app(tmp_path, broker) as (app, _):
            async with _owner_and_guest(app) as (owner, guest):
                await owner.put("/api/preferences", json={"cloud_preferred_tasks": ["qa"]})
                first = await owner.post("/api/chat", json={"prompt": "What is a cat?", "mode": "auto_cloud"})
                assert first.json()["route"] == "cloud" and first.json()["reason"] == "cloud_preferred"
                code = await owner.post(
                    "/api/chat",
                    json={"prompt": "Write a python function to add numbers", "mode": "auto_cloud"},
                )
                assert code.json()["route"] == "local"
                ask = await owner.post("/api/chat", json={"prompt": "What is a cat?", "mode": "ask_before_cloud"})
                assert ask.status_code == 202
                local = await owner.post("/api/chat", json={"prompt": "What is a cat?", "mode": "local_only"})
                assert local.json()["route"] == "local"
                blocked = await owner.post(
                    "/api/chat", json={"prompt": "Card CARD-1234, what is a cat?", "mode": "auto_cloud"}
                )
                assert blocked.json().get("route") != "cloud"
                assert (
                    await guest.post("/api/chat", json={"prompt": "What is a cat?", "mode": "auto_cloud"})
                ).json()["route"] == "local"
                cloud.failing.add("alpha.example.invalid")
                cloud.calls.clear()
                failover = await owner.post("/api/chat", json={"prompt": "What is a cat?", "mode": "cloud_only"})
                assert failover.json()["model_id"] == "beta"
                assert cloud.calls == ["alpha.example.invalid", "beta.example.invalid"]
                cloud.failing.add("beta.example.invalid")
                fallback = await owner.post("/api/chat", json={"prompt": "What is a cat?", "mode": "auto_cloud"})
                assert fallback.status_code == 200 and fallback.json()["route"] == "local"

    asyncio.run(scenario())


def test_requests_queue_and_stop_cancels_generation(tmp_path: Path) -> None:
    async def scenario() -> None:
        broker = build_mock_broker()
        provider = broker.dispatcher._providers["mock-general"]
        original = provider.generate

        async def slow_generate(payload: object, model_id: str, *args: object) -> object:
            # The mock only reports latency; really wait so Stop has work to cancel.
            if model_id == "mock-general":
                await asyncio.sleep(3)
            return await original(payload, model_id, *args)  # type: ignore[arg-type]

        provider.generate = slow_generate  # type: ignore[method-assign]
        async with _app(tmp_path, broker) as (app, _):
            async with _owner_and_guest(app) as (owner, guest):
                started = time.perf_counter()
                running = asyncio.create_task(owner.post("/api/chat", json={"prompt": "What is a cat?"}))
                await asyncio.sleep(0.3)
                assert (await owner.post("/api/chat/cancel", json={})).json()["cancelled"] == 1
                stopped = await running
                assert stopped.json()["status"] == "cancelled"
                assert time.perf_counter() - started < 2.5
                # The slot is free again: a follow-up prompt is answered.
                quick = await owner.post(
                    "/api/chat",
                    json={"prompt": "Write a python function", "preferred_model_id": "mock-specialist"},
                )
                assert quick.status_code == 200
        fast = build_mock_broker()
        async with _app(tmp_path / "second", fast) as (app, _):
            async with _owner_and_guest(app) as (owner, guest):
                replies = await asyncio.gather(
                    *(owner.post("/api/chat", json={"prompt": f"Question {n}?"}) for n in range(4))
                )
                assert [reply.status_code for reply in replies] == [200, 200, 200, 200]

    asyncio.run(scenario())


def test_benchmark_records_speed_only(tmp_path: Path) -> None:
    async def scenario() -> None:
        async with _app(tmp_path, build_mock_broker()) as (app, database):
            async with _owner_and_guest(app) as (owner, guest):
                run = (await owner.post("/api/models/benchmark", json={})).json()
                assert [item["ok"] for item in run["results"]] == [True, True]
                active = [m for m in run["overview"]["models"] if m["status"] == "active"]
                assert all(m["benchmark"]["runs"] == 2 for m in active)
            with database.connect() as connection:
                columns = [row[1] for row in connection.execute("PRAGMA table_info(model_benchmarks)")]
            assert not {"prompt", "answer", "text"} & set(columns)

    asyncio.run(scenario())


def test_candidates_need_owner_license_approval_bound_to_digest(tmp_path: Path) -> None:
    database = LocalDatabase(tmp_path / "var")
    database.migrate()
    candidates = load_candidates()
    assert {item.id for item in candidates.models} >= {"phi4-mini", "llama32-3b", "gemma3-4b"}
    assert all(item.verification.value == "unverified" for item in candidates.models)
    assert "phi4-mini" not in {item.id for item in effective_catalog(database).models}
    LicenseApprovals(database).approve(candidates.models[0], "owner")
    promoted = effective_catalog(database)
    assert trusted_manifest(promoted, candidates.models[0].id).verification.value == "verified"
    with database.write() as connection:
        connection.execute("UPDATE license_approvals SET pinned_digest = ?", ("0" * 64,))
    assert candidates.models[0].id not in {item.id for item in effective_catalog(database).models}


@pytest.mark.parametrize(
    ("candidate", "expected"),
    [
        ("::", False),
        ("::-1", False),
        ("2.1", False),
        ("1.2.3", False),
        ("192.168.1.10", True),
        ("2001:db8:85a3::8a2e:370:7334", True),
    ],
)
def test_ip_detection_ignores_code_and_numbers(candidate: str, expected: bool) -> None:
    assert plausible_ip_address(candidate) is expected
