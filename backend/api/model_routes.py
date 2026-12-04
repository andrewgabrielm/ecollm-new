"""Local models: status, owner license review, downloads and on-device benchmarks.

Only catalog entries can be installed: the reviewed baseline plus candidates
whose license the owner approved in the app (bound to the exact registry
digest). Installs reuse the bound plan / registry re-check / post-install
digest verification flow; the UI can never name an arbitrary tag or URL.

Benchmarks send one fixed public prompt to each eligible local model through
the normal guarded chat path (local-only, cache off). Only timings and token
rates are stored; they measure speed on this device, never quality.
"""

from __future__ import annotations

import statistics
from datetime import datetime
from time import time
from typing import Annotated, Any, Literal

from fastapi import APIRouter, Depends, Request, Security
from fastapi import Path as PathParam
from pydantic import Field, StrictBool, StrictInt, StrictStr
from starlette.responses import JSONResponse

from backend.api.routes import _broker, _is_owner, _require_session, _user_preferences, write_key
from backend.api.schemas import ChatRequest, ChatResponse, GenerationOptions
from backend.broker.orchestrator import activate_local_model
from backend.contracts import ContractModel, ExecutionMode, TaskCategory
from backend.model_management.candidates import (
    LicenseApprovals,
    effective_catalog,
    load_candidates,
)
from backend.model_management.hardware import resource_reason
from backend.model_management.initial_install import (
    InitialInstallError,
    InstallPlan,
    plan_install,
    trusted_manifest,
)
from backend.model_management.manifest import ModelManifest, VerificationStatus
from backend.storage.auth import SessionRecord
from backend.storage.connection import LocalDatabase

model_router = APIRouter(prefix="/api/models")

_MAX_PLANS = 16
_BENCH_PROMPT = "In two sentences, explain why the sky looks blue during the day."
_BENCH_RUNS = 2
ModelId = Annotated[str, PathParam(pattern=r"^[a-z0-9][a-z0-9._-]{0,63}$")]

ModelStatus = Literal["active", "installed_inactive", "not_installed"]


class BenchmarkInfo(ContractModel):
    measured_at: float
    runs: StrictInt
    median_total_ms: float | None = None
    output_tokens_per_second: float | None = None
    load_ms: float | None = None


class LocalModelInfo(ContractModel):
    id: StrictStr
    runtime_tag: StrictStr
    family: StrictStr
    tasks: tuple[TaskCategory, ...]
    size_bytes: StrictInt | None = None
    memory_bytes: StrictInt | None = None
    status: ModelStatus
    resident: StrictBool | None = None
    installable: StrictBool = False
    blocked_reason: StrictStr | None = None
    suggested: StrictBool = False
    suggestion_reason: StrictStr | None = None
    license: StrictStr | None = None
    license_url: StrictStr | None = None
    license_status: Literal["approved", "needs_review"] = "approved"
    restart_required: StrictBool = False
    benchmark: BenchmarkInfo | None = None


class HardwareSummary(ContractModel):
    platform: StrictStr | None = None
    ram_bytes: StrictInt | None = None
    available_ram_bytes: StrictInt | None = None
    model_store_free_bytes: StrictInt | None = None


class ModelsOverview(ContractModel):
    mode: Literal["mock", "real", "injected"]
    runtime_available: StrictBool
    hardware: HardwareSummary
    models: tuple[LocalModelInfo, ...]
    uncovered_tasks: tuple[TaskCategory, ...]
    managed_limit: StrictInt = 3
    is_owner: StrictBool = False


class InstallPlanResponse(ContractModel):
    model_id: StrictStr
    runtime_tag: StrictStr
    pinned_digest: StrictStr
    size_bytes: StrictInt
    required_disk_bytes: StrictInt
    expires_at: datetime
    approval_digest: StrictStr


class InstallRequest(ContractModel):
    approval_digest: Annotated[StrictStr, Field(pattern=r"^[a-f0-9]{64}$")]


class InstallResult(ContractModel):
    status: Literal["installed", "failed"]
    model_id: StrictStr
    error: StrictStr | None = None
    overview: ModelsOverview | None = None


class BenchmarkResult(ContractModel):
    model_id: StrictStr
    ok: StrictBool
    error: StrictStr | None = None
    benchmark: BenchmarkInfo | None = None


class BenchmarkRunResponse(ContractModel):
    results: tuple[BenchmarkResult, ...]
    overview: ModelsOverview


def _database(request: Request) -> LocalDatabase | None:
    database = getattr(request.app.state, "database", None)
    return database if isinstance(database, LocalDatabase) else None


def _monitor(request: Request) -> Any:
    return getattr(_broker(request), "monitor", None)


def _tasks(manifest: ModelManifest) -> tuple[TaskCategory, ...]:
    return tuple(dict.fromkeys(item.task for item in manifest.capability_benchmark))


def _benchmarks(request: Request) -> dict[str, BenchmarkInfo]:
    database = _database(request)
    if database is None:
        return {}
    with database.connect() as connection:
        rows = connection.execute(
            "SELECT model_id, measured_at, runs, median_total_ms, output_tokens_per_second, "
            "load_ms FROM model_benchmarks"
        ).fetchall()
    return {
        str(row[0]): BenchmarkInfo(
            measured_at=float(row[1]),
            runs=int(row[2]),
            median_total_ms=row[3],
            output_tokens_per_second=row[4],
            load_ms=row[5],
        )
        for row in rows
    }


def _license_url(manifest: ModelManifest) -> str | None:
    reference = manifest.license_review.reference
    return reference.uri if reference is not None else None


def build_overview(request: Request, session: SessionRecord) -> ModelsOverview:
    broker = _broker(request)
    snapshot = broker.registry.snapshot()
    eligible = set(snapshot.eligible_model_ids)
    monitor = _monitor(request)
    mode = broker.health_status().mode
    benchmarks = _benchmarks(request)
    owner = _is_owner(request, session)
    if monitor is None:
        # Mock/injected: show the broker's own roster; installs are disabled.
        models = tuple(
            LocalModelInfo(
                id=entry.manifest.id,
                runtime_tag=entry.manifest.runtime_tag,
                family=entry.manifest.family,
                tasks=_tasks(entry.manifest),
                size_bytes=entry.manifest.size_bytes,
                memory_bytes=entry.manifest.memory_bytes,
                status="active" if entry.manifest.id in eligible else "not_installed",
                blocked_reason=None if entry.manifest.id in eligible else "mock_mode",
                benchmark=benchmarks.get(entry.manifest.id),
            )
            for entry in snapshot.roster.entries
        )
        covered = {task for item in models if item.status == "active" for task in item.tasks}
        return ModelsOverview(
            mode=mode,
            runtime_available=False,
            hardware=HardwareSummary(),
            models=models,
            uncovered_tasks=tuple(task for task in TaskCategory if task not in covered),
            is_owner=owner,
        )
    hardware = monitor.hardware
    runtime = monitor.runtime
    catalog = effective_catalog(_database(request))
    served = {item.id for item in monitor.catalog.models}
    inventory = {item.runtime_tag: item for item in runtime.inventory.models}
    verified = [m for m in catalog.models if m.verification == VerificationStatus.VERIFIED]
    verified_ids = {m.id for m in verified}
    managed_installed = sum(
        1
        for m in verified
        if (seen := inventory.get(m.runtime_tag)) and seen.digest == m.pinned_digest
    )
    covered = {task for m in verified if m.id in eligible for task in _tasks(m)}
    uncovered = tuple(task for task in TaskCategory if task not in covered)
    rows: list[LocalModelInfo] = []
    for manifest in verified:
        seen = inventory.get(manifest.runtime_tag)
        installed = seen is not None and seen.digest == manifest.pinned_digest
        status: ModelStatus = (
            "active"
            if manifest.id in eligible
            else "installed_inactive"
            if installed
            else "not_installed"
        )
        blocked: str | None = None
        installable = False
        if not installed:
            if not runtime.available:
                blocked = "runtime_unavailable"
            elif managed_installed >= 3:
                blocked = "managed_model_limit"
            elif not owner:
                blocked = "owner_only"
            else:
                blocked = resource_reason(manifest, hardware, installation=True)
            installable = blocked is None
        gains = [task for task in _tasks(manifest) if task in uncovered]
        suggested = installable and bool(gains)
        rows.append(
            LocalModelInfo(
                id=manifest.id,
                runtime_tag=manifest.runtime_tag,
                family=manifest.family,
                tasks=_tasks(manifest),
                size_bytes=manifest.size_bytes,
                memory_bytes=manifest.memory_bytes,
                status=status,
                resident=seen.resident if seen is not None else None,
                installable=installable,
                blocked_reason=blocked,
                suggested=suggested,
                suggestion_reason=(
                    "Covers tasks no active model declares: " + ", ".join(t.value for t in gains)
                    if suggested
                    else None
                ),
                license=manifest.license_review.identifier,
                license_url=_license_url(manifest),
                license_status="approved",
                restart_required=installed and manifest.id not in served,
                benchmark=benchmarks.get(manifest.id),
            )
        )
    for candidate in load_candidates().models:
        if candidate.id in verified_ids:
            continue
        rows.append(
            LocalModelInfo(
                id=candidate.id,
                runtime_tag=candidate.runtime_tag,
                family=candidate.family,
                tasks=_tasks(candidate),
                size_bytes=candidate.size_bytes,
                memory_bytes=candidate.memory_bytes,
                status="not_installed",
                blocked_reason="license_review_required",
                license=candidate.license_review.identifier,
                license_url=_license_url(candidate),
                license_status="needs_review",
            )
        )
    return ModelsOverview(
        mode=mode,
        runtime_available=bool(runtime.available),
        hardware=HardwareSummary(
            platform=hardware.context.platform,
            ram_bytes=hardware.context.ram_bytes,
            available_ram_bytes=hardware.available_ram_bytes,
            model_store_free_bytes=hardware.model_store_free_bytes,
        ),
        models=tuple(rows),
        uncovered_tasks=uncovered,
        is_owner=owner,
    )


def _plans(request: Request) -> dict[str, InstallPlan]:
    plans = getattr(request.app.state, "install_plans", None)
    if not isinstance(plans, dict):
        plans = {}
        request.app.state.install_plans = plans
    return plans


def _fail(model_id: str, code: str, status: int = 409) -> JSONResponse:
    # Error codes are fixed identifiers from the install flow, never input echo.
    return JSONResponse(
        InstallResult(status="failed", model_id=model_id, error=code).model_dump(
            mode="json", exclude_none=True
        ),
        status_code=status,
    )


@model_router.get("", response_model=ModelsOverview)
async def models_overview(
    request: Request,
    session: Annotated[SessionRecord, Depends(_require_session)],
) -> ModelsOverview:
    monitor = _monitor(request)
    if monitor is not None:
        await monitor.refresh()
    return build_overview(request, session)


@model_router.post("/benchmark", response_model=BenchmarkRunResponse)
async def run_benchmark(
    request: Request,
    session: Annotated[SessionRecord, Depends(_require_session)],
    _token: Annotated[str | None, Security(write_key)] = None,
) -> BenchmarkRunResponse:
    broker = _broker(request)
    database = _database(request)
    # Cache, learning and per-task pins are off so each run is a real
    # generation by exactly the requested model.
    preferences = _user_preferences(request, session).model_copy(
        update={"exact_cache_enabled": False, "local_learning_enabled": False, "task_models": ()}
    )
    results: list[BenchmarkResult] = []
    for model_id in broker.registry.snapshot().eligible_model_ids:
        totals: list[float] = []
        rates: list[float] = []
        loads: list[float] = []
        error: str | None = None
        for _ in range(_BENCH_RUNS):
            outcome = await broker.chat(
                ChatRequest(
                    prompt=_BENCH_PROMPT,
                    mode=ExecutionMode.LOCAL_ONLY,
                    sensitivity_scope="non_sensitive",
                    preferred_model_id=model_id,
                    options=GenerationOptions(max_output_tokens=96, temperature=0.0),
                ),
                preferences=preferences,
            )
            if not isinstance(outcome, ChatResponse) or outcome.model_id != model_id:
                code = getattr(outcome, "error_code", None)
                error = str(code.value if code is not None else "other_model_answered")
                break
            totals.append(outcome.timings.total_ms)
            metrics = outcome.generation_metrics
            if metrics is not None and metrics.output_tokens_per_second is not None:
                rates.append(metrics.output_tokens_per_second)
            if metrics is not None and metrics.load_ms is not None:
                loads.append(metrics.load_ms)
        if error is not None or not totals:
            results.append(BenchmarkResult(model_id=model_id, ok=False, error=error))
            continue
        info = BenchmarkInfo(
            measured_at=time(),
            runs=len(totals),
            median_total_ms=statistics.median(totals),
            output_tokens_per_second=statistics.median(rates) if rates else None,
            load_ms=max(loads) if loads else None,
        )
        if database is not None:
            with database.write() as connection:
                connection.execute(
                    "INSERT OR REPLACE INTO model_benchmarks (model_id, model_version, "
                    "measured_at, runs, median_total_ms, output_tokens_per_second, load_ms) "
                    "VALUES (?, ?, ?, ?, ?, ?, ?)",
                    (
                        model_id,
                        broker.dispatcher._target(model_id).model_version,
                        info.measured_at,
                        info.runs,
                        info.median_total_ms,
                        info.output_tokens_per_second,
                        info.load_ms,
                    ),
                )
        results.append(BenchmarkResult(model_id=model_id, ok=True, benchmark=info))
    return BenchmarkRunResponse(results=tuple(results), overview=build_overview(request, session))


@model_router.post("/{model_id}/license", response_model=ModelsOverview)
async def approve_license(
    model_id: ModelId,
    request: Request,
    session: Annotated[SessionRecord, Depends(_require_session)],
    _token: Annotated[str | None, Security(write_key)] = None,
) -> JSONResponse:
    """Owner sign-off that they reviewed this candidate's license, bound to its digest."""
    database = _database(request)
    candidate = next((m for m in load_candidates().models if m.id == model_id), None)
    if database is None or candidate is None:
        return _fail(model_id, "unknown_candidate", 404)
    if not _is_owner(request, session):
        return _fail(model_id, "owner_only", 403)
    LicenseApprovals(database).approve(candidate, session.username)
    return JSONResponse(build_overview(request, session).model_dump(mode="json"))


@model_router.post("/{model_id}/plan", response_model=InstallPlanResponse)
async def plan_model_install(
    model_id: ModelId,
    request: Request,
    session: Annotated[SessionRecord, Depends(_require_session)],
    _token: Annotated[str | None, Security(write_key)] = None,
) -> JSONResponse:
    monitor = _monitor(request)
    if monitor is None:
        return _fail(model_id, "real_runtime_required")
    if not _is_owner(request, session):
        return _fail(model_id, "owner_only", 403)
    await monitor.refresh()
    catalog = effective_catalog(_database(request))
    try:
        plan = plan_install(
            catalog,
            model_id,
            monitor.hardware,
            monitor.runtime.inventory,
            monitor.control.endpoint,
        )
        manifest = trusted_manifest(catalog, model_id)
    except InitialInstallError as exc:
        return _fail(model_id, exc.code)
    plans = _plans(request)
    if len(plans) >= _MAX_PLANS:
        plans.pop(next(iter(plans)))
    plans[plan.approval_digest] = plan
    return JSONResponse(
        InstallPlanResponse(
            model_id=plan.model_id,
            runtime_tag=manifest.runtime_tag,
            pinned_digest=plan.pinned_digest,
            size_bytes=manifest.size_bytes or 0,
            required_disk_bytes=plan.required_disk_bytes,
            expires_at=plan.expires_at,
            approval_digest=plan.approval_digest,
        ).model_dump(mode="json")
    )


@model_router.post("/{model_id}/install", response_model=InstallResult)
async def install_model(
    model_id: ModelId,
    body: InstallRequest,
    request: Request,
    session: Annotated[SessionRecord, Depends(_require_session)],
    _token: Annotated[str | None, Security(write_key)] = None,
) -> JSONResponse:
    monitor = _monitor(request)
    if monitor is None:
        return _fail(model_id, "real_runtime_required")
    if not _is_owner(request, session):
        return _fail(model_id, "owner_only", 403)
    # Single use: the plan is removed before the download starts.
    plan = _plans(request).pop(body.approval_digest, None)
    if plan is None or plan.model_id != model_id:
        return _fail(model_id, "approval_conflict")
    catalog = effective_catalog(_database(request))
    try:
        manifest = trusted_manifest(catalog, model_id)
        await monitor.refresh()
        control = monitor.control
        # The control was built from the startup catalog; give it the effective
        # one so a newly approved candidate passes its own trust check.
        control.catalog = catalog
        await control.install_authorized(manifest, plan, body.approval_digest, monitor.hardware)
    except InitialInstallError as exc:
        return _fail(model_id, exc.code)
    # Models known at startup are served immediately; a newly approved
    # candidate joins routing after a restart (reported as restart_required).
    if any(item.id == model_id for item in monitor.catalog.models):
        activate_local_model(_broker(request), manifest)
    await monitor.refresh()
    return JSONResponse(
        InstallResult(
            status="installed", model_id=model_id, overview=build_overview(request, session)
        ).model_dump(mode="json", exclude_none=True)
    )
