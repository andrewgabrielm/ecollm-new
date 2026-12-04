"""API routes; chat broker, preferences and cache management."""

import asyncio
from typing import Annotated, Any, cast
from uuid import UUID, uuid4

from fastapi import APIRouter, Depends, HTTPException, Request, Security
from fastapi.security import APIKeyHeader
from starlette.responses import JSONResponse

from backend.api.schemas import (
    ApprovalRequest,
    ApprovalRequiredResponse,
    AuthCredentials,
    AuthStatusResponse,
    AuthUserResponse,
    ChatCancelResponse,
    MaskTermsResponse,
    MaskTermsUpdate,
    CloudTestResult,
    TaskModelChoice,
    UnclaimedConversationsResponse,
    CacheClearedResponse,
    PasswordChangeRequest,
    CancelledResponse,
    CatalogModel,
    CatalogResponse,
    ChatRequest,
    ChatResponse,
    CloudApiKeyUpdate,
    CloudDestinationCreate,
    CloudDestinationInfo,
    CloudDestinationsResponse,
    CloudModelOptions,
    CloudModelUpdate,
    CloudPresetInfo,
    CloudPresetsResponse,
    ConversationDetail,
    ConversationListResponse,
    ConversationMessage,
    ConversationSaveRequest,
    ConversationSummary,
    ErrorResponse,
    HealthResponse,
    MetricsResponse,
    PreferencesResponse,
    PreferencesUpdateRequest,
)
from backend.broker.orchestrator import (
    ChatOrchestrator,
    ChatOutcome,
    attach_cloud_destination,
    detach_cloud_destination,
)
from backend.config.cloud_presets import CLOUD_PRESETS
from backend.config.loader import CloudDestinationConfig
from backend.contracts import ErrorCode
from backend.profiles.preferences import PreferenceProfile, TaskModelPreference
from backend.storage.auth import (
    AuthError,
    AuthLockedError,
    AuthStore,
    SessionRecord,
    WorkspaceState,
)
from backend.privacy.custom_terms import CustomTermError
from backend.storage.cloud_credentials import CloudCredentialStore, remember_supported
from backend.storage.mask_terms import MaskTermStore
from backend.storage.cloud_destinations import CloudDestinationStore
from backend.storage.connection import StorageError
from backend.storage.conversations import ConversationStore, SavedMessage
from backend.telemetry import TelemetryRecorder, TelemetryStore, aggregate
from backend.telemetry.types import TelemetrySummary

router = APIRouter(prefix="/api")
write_key = APIKeyHeader(
    name="X-Local-Token", auto_error=False, description="Environment-only local write authorization"
)
_SESSION_COOKIE = "ecolm_session"


def _auth_store(request: Request) -> AuthStore | None:
    store = getattr(request.app.state, "auth", None)
    return store if isinstance(store, AuthStore) else None


def _require_session(request: Request) -> SessionRecord:
    store = _auth_store(request)
    cookie = request.cookies.get(_SESSION_COOKIE)
    if store is None or not cookie:
        raise HTTPException(status_code=401, detail="Authentication required")
    session = store.authenticate(cookie)
    if session is None:
        raise HTTPException(status_code=401, detail="Authentication required")
    return session


def _profile_store(request: Request) -> Any:
    return getattr(request.app.state, "profile_store", None)


def _profile_id(session: SessionRecord) -> str:
    # Profile ids must start with a letter; a bare UUID only sometimes does.
    return f"u{session.user_id.hex}"


def _user_preferences(request: Request, session: SessionRecord) -> PreferenceProfile:
    """Each account keeps its own preferences; new accounts start with everything off."""
    store = _profile_store(request)
    if store is None:
        return _broker(request).preferences
    return cast(PreferenceProfile, store.load(_profile_id(session)))


def _mask_terms(request: Request) -> MaskTermStore | None:
    store = getattr(request.app.state, "mask_terms", None)
    return store if isinstance(store, MaskTermStore) else None


def _terms_for(request: Request, session: SessionRecord) -> tuple[str, ...]:
    store = _mask_terms(request)
    return store.load(session.user_id) if store is not None else ()


def _running(request: Request) -> dict[UUID, set[asyncio.Task[Any]]]:
    running = getattr(request.app.state, "running_chats", None)
    if not isinstance(running, dict):
        running = {}
        request.app.state.running_chats = running
    return running


def _broker(request: Request) -> ChatOrchestrator:
    return cast(ChatOrchestrator, request.app.state.broker)


def _render(result: ChatOutcome) -> JSONResponse:
    status = 202 if isinstance(result, ApprovalRequiredResponse) else 200
    if isinstance(result, ErrorResponse):
        status = {
            ErrorCode.INVALID_REQUEST: 422,
            ErrorCode.UNAVAILABLE: 503,
            ErrorCode.TIMEOUT: 504,
            ErrorCode.POLICY_BLOCKED: 403,
            ErrorCode.APPROVAL_CONFLICT: 409,
            ErrorCode.VALIDATION_FAILED: 502,
            ErrorCode.PRIVACY_FAILED: 503,
            ErrorCode.OUTPUT_BLOCKED: 502,
        }.get(result.error_code, 500)
    return JSONResponse(result.model_dump(mode="json", exclude_none=True), status_code=status)


_responses: dict[int | str, dict[str, Any]] = {
    code: {"model": ErrorResponse} for code in (403, 409, 422, 500, 502, 503, 504)
}


@router.post(
    "/chat",
    response_model=ChatResponse | ApprovalRequiredResponse | ErrorResponse,
    responses={**_responses, 202: {"model": ApprovalRequiredResponse}},
)
async def chat(
    body: ChatRequest,
    request: Request,
    session: Annotated[SessionRecord, Depends(_require_session)],
    _token: Annotated[str | None, Security(write_key)] = None,
) -> JSONResponse:
    broker = _broker(request)
    preferences = _user_preferences(request, session)
    bucket = _running(request).setdefault(session.user_id, set())
    task = asyncio.create_task(
        broker.chat(
            body, preferences=preferences, mask_terms=_terms_for(request, session)
        )
    )
    bucket.add(task)
    try:
        outcome = await task
    except asyncio.CancelledError:
        current = asyncio.current_task()
        if current is not None and current.cancelling():
            raise
        # The owner pressed Stop: generation was cancelled, not just ignored.
        return _render(CancelledResponse(request_id=uuid4(), reason="cancel"))
    finally:
        bucket.discard(task)
    _record_telemetry(request, outcome, broker, session, preferences)
    return _render(outcome)


@router.post("/chat/cancel", response_model=ChatCancelResponse)
async def cancel_chat(
    request: Request,
    session: Annotated[SessionRecord, Depends(_require_session)],
    _token: Annotated[str | None, Security(write_key)] = None,
) -> ChatCancelResponse:
    """Stop this account's running or queued generations.

    Cancelling the request task closes the runtime HTTP request, so Ollama
    stops generating too, and the slot frees for the next prompt.
    """
    tasks = [item for item in _running(request).get(session.user_id, set()) if not item.done()]
    for item in tasks:
        item.cancel()
    return ChatCancelResponse(cancelled=len(tasks))


@router.post(
    "/chat/{request_id}/approval",
    response_model=ChatResponse | CancelledResponse | ErrorResponse,
    responses=_responses,
)
async def approval(
    request_id: UUID,
    body: ApprovalRequest,
    request: Request,
    _session: Annotated[SessionRecord, Depends(_require_session)],
    _token: Annotated[str | None, Security(write_key)] = None,
) -> JSONResponse:
    broker = _broker(request)
    outcome = await broker.approval(request_id, body)
    _record_telemetry(request, outcome, broker, _session, _user_preferences(request, _session))
    return _render(outcome)


@router.get("/health", response_model=HealthResponse)
async def health_status(request: Request) -> HealthResponse:
    return _broker(request).health_status()


@router.get("/metrics", response_model=MetricsResponse)
async def metrics_status(request: Request) -> MetricsResponse:
    return _broker(request).metrics_status()


def _learned_router_available(request: Request) -> bool:
    active = getattr(_broker(request)._router, "active_artifact_id", None)
    return active is not None


def _preferences_response(
    profile: PreferenceProfile, request: Request | None = None
) -> PreferencesResponse:
    return PreferencesResponse(
        exact_cache_enabled=profile.exact_cache_enabled,
        persistent_analytics_enabled=profile.persistent_analytics_enabled,
        local_learning_enabled=profile.local_learning_enabled,
        workload_persistence_enabled=profile.workload_persistence_enabled,
        mode=profile.mode,
        cloud_preferred_tasks=profile.cloud_preferred_tasks,
        task_models=tuple(
            TaskModelChoice(task=item.task, model_id=item.model_id) for item in profile.task_models
        ),
        learned_router_available=_learned_router_available(request) if request else False,
    )


@router.get("/preferences", response_model=PreferencesResponse)
async def get_preferences(
    request: Request,
    session: Annotated[SessionRecord, Depends(_require_session)],
) -> PreferencesResponse:
    return _preferences_response(_user_preferences(request, session), request)


@router.put("/preferences", response_model=PreferencesResponse)
async def update_preferences(
    body: PreferencesUpdateRequest,
    request: Request,
    session: Annotated[SessionRecord, Depends(_require_session)],
    _token: Annotated[str | None, Security(write_key)] = None,
) -> PreferencesResponse:
    profile_store = _profile_store(request)
    current = _user_preferences(request, session)
    updates: dict[str, Any] = body.model_dump(exclude_none=True)
    if body.task_models is not None:
        updates["task_models"] = tuple(
            TaskModelPreference(task=item.task, model_id=item.model_id).model_dump()
            for item in body.task_models
        )
    try:
        new_profile = PreferenceProfile.model_validate(
            {**current.model_dump(), **updates, "profile_id": _profile_id(session)}
        )
    except ValueError:
        invalid = ErrorResponse(request_id=uuid4(), error_code=ErrorCode.INVALID_REQUEST)
        return cast(PreferencesResponse, _render(invalid))
    if profile_store is not None:
        profile_store.save(new_profile)
    user = str(session.user_id)
    # Consent is per account now: opting out removes only this account's data.
    if not new_profile.persistent_analytics_enabled:
        store = _telemetry_store(request)
        if store is not None:
            store.delete_all(user_id=user)
    # Opting out of saved chats purges what was already written, so stored text
    # never outlives the consent that allowed it.
    if not new_profile.workload_persistence_enabled:
        conversations = _conversation_store(request)
        if conversations is not None:
            conversations.delete_all(owner=session.user_id)
    return _preferences_response(new_profile, request)


@router.post("/preferences/reset", response_model=PreferencesResponse)
async def reset_preferences(
    request: Request,
    session: Annotated[SessionRecord, Depends(_require_session)],
    _token: Annotated[str | None, Security(write_key)] = None,
) -> PreferencesResponse:
    profile_store = _profile_store(request)
    defaults = PreferenceProfile(profile_id=_profile_id(session))
    if profile_store is not None:
        profile_store.save(defaults)
    store = _telemetry_store(request)
    if store is not None:
        store.delete_all(user_id=str(session.user_id))
    conversations = _conversation_store(request)
    if conversations is not None:
        conversations.delete_all(owner=session.user_id)
    return _preferences_response(defaults, request)


@router.get("/catalog", response_model=CatalogResponse)
async def catalog(request: Request) -> CatalogResponse:
    snapshot = _broker(request).registry.snapshot()
    status_by_id = {status.model_id: status for status in snapshot.catalog_statuses}
    rows = tuple(
        CatalogModel(
            model_id=entry.manifest.id,
            manifest_version=entry.manifest.version,
            family=entry.manifest.family,
            quantization=entry.manifest.quantization,
            verified=status_by_id[entry.manifest.id].verified,
            installed=status_by_id[entry.manifest.id].installed is True,
            resident=status_by_id[entry.manifest.id].resident,
            eligible=status_by_id[entry.manifest.id].eligible,
        )
        for entry in snapshot.roster.entries
        if entry.manifest.id in status_by_id
    )
    return CatalogResponse(
        models=rows,
        hardware_known=snapshot.hardware.platform is not None,
        mock_mode=snapshot.mock_mode,
    )


@router.delete("/cache", response_model=CacheClearedResponse)
async def clear_cache(
    request: Request,
    _session: Annotated[SessionRecord, Depends(_require_session)],
    _token: Annotated[str | None, Security(write_key)] = None,
) -> CacheClearedResponse:
    broker = _broker(request)
    cache = broker.cache
    deleted = cache.delete_all() if cache is not None else 0
    return CacheClearedResponse(deleted=deleted)


def _conversation_store(request: Request) -> ConversationStore | None:
    store = getattr(request.app.state, "conversations", None)
    if isinstance(store, ConversationStore):
        return store
    return None


def _saving_enabled(request: Request, session: SessionRecord) -> bool:
    return _user_preferences(request, session).workload_persistence_enabled


@router.get("/conversations", response_model=ConversationListResponse)
async def list_conversations(
    request: Request,
    session: Annotated[SessionRecord, Depends(_require_session)],
) -> ConversationListResponse:
    enabled = _saving_enabled(request, session)
    store = _conversation_store(request)
    if store is None or not enabled:
        return ConversationListResponse(enabled=enabled)
    return ConversationListResponse(
        enabled=True,
        conversations=tuple(
            ConversationSummary(
                id=item.id,
                title=item.title,
                created_at=item.created_at,
                updated_at=item.updated_at,
                message_count=item.message_count,
            )
            for item in store.list(owner=session.user_id)
        ),
    )


@router.put("/conversations", response_model=ConversationListResponse)
async def save_conversation(
    body: ConversationSaveRequest,
    request: Request,
    session: Annotated[SessionRecord, Depends(_require_session)],
    _token: Annotated[str | None, Security(write_key)] = None,
) -> ConversationListResponse:
    enabled = _saving_enabled(request, session)
    store = _conversation_store(request)
    # Saving is refused rather than silently skipped while the preference is
    # off, so a client cannot believe it persisted a conversation that was not.
    if store is None or not enabled:
        return ConversationListResponse(enabled=enabled)
    try:
        store.save(
            body.id,
            tuple(
                SavedMessage(role=item.role, content=item.content, model_id=item.model_id)
                for item in body.messages
            ),
            owner=session.user_id,
        )
    except (ValueError, StorageError):
        # Bounds are already enforced by the request schema, so this is a
        # storage-level refusal. Return the current list rather than naming the
        # cause; the absent conversation is itself the signal.
        return await list_conversations(request, session)
    return await list_conversations(request, session)


@router.get("/conversations/{conversation_id}", response_model=ConversationDetail)
async def read_conversation(
    conversation_id: UUID,
    request: Request,
    session: Annotated[SessionRecord, Depends(_require_session)],
) -> ConversationDetail:
    store = _conversation_store(request)
    if store is None or not _saving_enabled(request, session):
        return ConversationDetail(id=conversation_id)
    return ConversationDetail(
        id=conversation_id,
        messages=tuple(
            ConversationMessage(role=item.role, content=item.content, model_id=item.model_id)
            for item in store.messages(conversation_id, owner=session.user_id)
        ),
    )


@router.delete("/conversations/{conversation_id}", response_model=CacheClearedResponse)
async def delete_conversation(
    conversation_id: UUID,
    request: Request,
    session: Annotated[SessionRecord, Depends(_require_session)],
    _token: Annotated[str | None, Security(write_key)] = None,
) -> CacheClearedResponse:
    store = _conversation_store(request)
    # Deletion is always honoured, including after the preference is turned off,
    # so stored text can never outlive consent.
    if store is None:
        return CacheClearedResponse(deleted=0)
    return CacheClearedResponse(deleted=store.delete(conversation_id, owner=session.user_id))


@router.delete("/conversations", response_model=CacheClearedResponse)
async def delete_all_conversations(
    request: Request,
    session: Annotated[SessionRecord, Depends(_require_session)],
    _token: Annotated[str | None, Security(write_key)] = None,
) -> CacheClearedResponse:
    store = _conversation_store(request)
    if store is None:
        return CacheClearedResponse(deleted=0)
    return CacheClearedResponse(deleted=store.delete_all(owner=session.user_id))


def _telemetry_store(request: Request) -> TelemetryStore | None:
    store = getattr(request.app.state, "telemetry", None)
    if isinstance(store, TelemetryStore):
        return store
    return None


def _record_telemetry(
    request: Request,
    outcome: ChatOutcome,
    broker: ChatOrchestrator,
    session: SessionRecord,
    preferences: PreferenceProfile,
) -> None:
    store = _telemetry_store(request)
    if store is None:
        return
    recorder = TelemetryRecorder(
        store,
        enabled=preferences.persistent_analytics_enabled,
        user_id=str(session.user_id),
    )
    if not recorder.enabled:
        return
    if isinstance(outcome, ChatResponse):
        recorder.record_chat_response(outcome)
    elif isinstance(outcome, ErrorResponse):
        recorder.record_error_response(
            outcome,
            task=None,
            router_type=broker.router.router_type,
            router_version=broker.router.router_version,
        )


@router.get("/telemetry", response_model=TelemetrySummary)
async def telemetry_summary(
    request: Request,
    session: Annotated[SessionRecord, Depends(_require_session)],
) -> TelemetrySummary:
    enabled = _user_preferences(request, session).persistent_analytics_enabled
    store = _telemetry_store(request)
    if store is None:
        return aggregate([], enabled=enabled, retention_days=30)
    return aggregate(
        store.iter_rows(user_id=str(session.user_id)) if enabled else [],
        enabled=enabled,
        retention_days=store.retention_days,
    )


@router.delete("/telemetry", response_model=CacheClearedResponse)
async def clear_telemetry(
    request: Request,
    _session: Annotated[SessionRecord, Depends(_require_session)],
    _token: Annotated[str | None, Security(write_key)] = None,
) -> CacheClearedResponse:
    store = _telemetry_store(request)
    deleted = store.delete_all(user_id=str(_session.user_id)) if store is not None else 0
    return CacheClearedResponse(deleted=deleted)


def _credentials(request: Request) -> CloudCredentialStore | None:
    store = getattr(request.app.state, "cloud_credentials", None)
    return store if isinstance(store, CloudCredentialStore) else None


def _cloud_response(request: Request) -> CloudDestinationsResponse:
    return CloudDestinationsResponse(
        destinations=_cloud_destinations(_broker(request), _credentials(request)),
        remember_supported=remember_supported() and _credentials(request) is not None,
    )


def _cloud_destinations(
    broker: ChatOrchestrator, credentials: CloudCredentialStore | None = None
) -> tuple[CloudDestinationInfo, ...]:
    rows: list[CloudDestinationInfo] = []
    stored = credentials.settings() if credentials is not None else {}
    ready = broker.ready_cloud_ids()
    active = ready[0] if ready else None
    for model_id, provider in broker.cloud_providers().items():
        destination = provider.destination
        rows.append(
            CloudDestinationInfo(
                model_id=destination.model_id,
                model_version=destination.model_version,
                display_name=destination.display_name,
                endpoint=destination.endpoint,
                runtime_model=provider.runtime_model,
                key_available=provider.describe(model_id).key_available,
                key_source=provider.key_source,
                ready=model_id in ready,
                active=model_id == active,
                key_remembered=bool(stored.get(model_id) and stored[model_id].key_remembered),
            )
        )
    return tuple(rows)


@router.get("/cloud", response_model=CloudDestinationsResponse)
async def cloud_destinations(request: Request) -> CloudDestinationsResponse:
    return _cloud_response(request)


@router.put("/cloud/{model_id}/key", response_model=CloudDestinationsResponse)
async def set_cloud_key(
    model_id: str,
    body: CloudApiKeyUpdate,
    request: Request,
    _session: Annotated[SessionRecord, Depends(_require_session)],
    _token: Annotated[str | None, Security(write_key)] = None,
) -> CloudDestinationsResponse:
    broker = _broker(request)
    providers = broker.cloud_providers()
    provider = providers.get(model_id)
    if provider is None:
        return _not_found_cloud(request)
    try:
        provider.set_api_key(body.api_key)
    except ValueError:
        return _not_found_cloud(request)
    credentials = _credentials(request)
    if credentials is not None:
        if body.remember and remember_supported():
            try:
                credentials.remember_key(model_id, body.api_key)
                provider.set_api_key(body.api_key, source="stored")
            except Exception:
                # Encryption failed: the key still works for this session only.
                credentials.forget_key(model_id)
        else:
            credentials.forget_key(model_id)
    return _cloud_response(request)


def _destination_store(request: Request) -> CloudDestinationStore | None:
    store = getattr(request.app.state, "cloud_destinations", None)
    if isinstance(store, CloudDestinationStore):
        return store
    return None


@router.get("/cloud/presets", response_model=CloudPresetsResponse)
async def cloud_presets(request: Request) -> CloudPresetsResponse:
    """Known providers the owner can add without typing an endpoint.

    Already-registered providers are omitted so the picker cannot offer a
    duplicate that POST /api/cloud would then refuse.
    """
    taken = set(_broker(request).cloud_providers())
    return CloudPresetsResponse(
        presets=tuple(
            CloudPresetInfo(
                model_id=item.model_id,
                display_name=item.display_name,
                endpoint=item.endpoint,
                health_endpoint=item.health_endpoint,
                note=item.note,
            )
            for item in CLOUD_PRESETS
            if item.model_id not in taken
        )
    )


@router.post("/cloud", response_model=CloudDestinationsResponse)
async def add_cloud_destination(
    body: CloudDestinationCreate,
    request: Request,
    _session: Annotated[SessionRecord, Depends(_require_session)],
    _token: Annotated[str | None, Security(write_key)] = None,
) -> CloudDestinationsResponse:
    """Register a new OpenAI-compatible destination.

    Adding one widens where sanitized text may be sent, so it needs the local
    write token and the same https/host validation the packaged entries get.
    Nothing is sent anywhere until a key is supplied and the mode allows cloud.
    """
    broker = _broker(request)
    store = _destination_store(request)
    if body.model_id in broker.cloud_providers():
        return _not_found_cloud(request)
    config = CloudDestinationConfig.model_validate(
        {**body.model_dump(), "model_version": "owner-v1"}
    )
    try:
        if store is not None:
            store.add(config)
        attach_cloud_destination(broker, config)
    except (ValueError, StorageError):
        if store is not None:
            store.remove(body.model_id)
        return _not_found_cloud(request)
    return _cloud_response(request)


@router.delete("/cloud/{model_id}", response_model=CloudDestinationsResponse)
async def remove_cloud_destination(
    model_id: str,
    request: Request,
    _session: Annotated[SessionRecord, Depends(_require_session)],
    _token: Annotated[str | None, Security(write_key)] = None,
) -> CloudDestinationsResponse:
    broker = _broker(request)
    store = _destination_store(request)
    # Only owner-added destinations are removable; packaged ones stay declared.
    if store is None or store.remove(model_id) == 0:
        return _not_found_cloud(request)
    credentials = _credentials(request)
    if credentials is not None:
        credentials.delete(model_id)
    await detach_cloud_destination(broker, model_id)
    return _cloud_response(request)


@router.get("/cloud/{model_id}/models", response_model=CloudModelOptions)
async def list_cloud_models(
    model_id: str,
    request: Request,
    _session: Annotated[SessionRecord, Depends(_require_session)],
    _token: Annotated[str | None, Security(write_key)] = None,
) -> CloudModelOptions:
    """Ask the destination which models this key can reach.

    Reaches the owner-declared destination carrying only the key, so it is a
    write-authorized route even though it reads: it spends the credential.
    """
    broker = _broker(request)
    provider = broker.cloud_providers().get(model_id)
    if provider is None:
        return CloudModelOptions(model_id=model_id)
    names = await provider.available_models(model_id)
    return CloudModelOptions(
        model_id=model_id,
        runtime_model=provider.runtime_model,
        models=names,
        reachable=bool(names),
    )


@router.put("/cloud/{model_id}/model", response_model=CloudDestinationsResponse)
async def set_cloud_model(
    model_id: str,
    body: CloudModelUpdate,
    request: Request,
    _session: Annotated[SessionRecord, Depends(_require_session)],
    _token: Annotated[str | None, Security(write_key)] = None,
) -> CloudDestinationsResponse:
    broker = _broker(request)
    providers = broker.cloud_providers()
    provider = providers.get(model_id)
    if provider is None:
        return _not_found_cloud(request)
    try:
        provider.set_runtime_model(body.runtime_model)
    except ValueError:
        return _not_found_cloud(request)
    store = _destination_store(request)
    if store is not None:
        store.update_runtime_model(model_id, provider.runtime_model)
    # Kept for every destination, including the packaged seed one, so the
    # chosen model survives a restart instead of reverting to "no model".
    credentials = _credentials(request)
    if credentials is not None:
        credentials.save_model(model_id, provider.runtime_model)
    return _cloud_response(request)


@router.delete("/cloud/{model_id}/key", response_model=CloudDestinationsResponse)
async def clear_cloud_key(
    model_id: str,
    request: Request,
    _session: Annotated[SessionRecord, Depends(_require_session)],
    _token: Annotated[str | None, Security(write_key)] = None,
) -> CloudDestinationsResponse:
    broker = _broker(request)
    providers = broker.cloud_providers()
    provider = providers.get(model_id)
    if provider is None:
        return _not_found_cloud(request)
    provider.clear_api_key()
    credentials = _credentials(request)
    if credentials is not None:
        credentials.forget_key(model_id)
    return _cloud_response(request)


@router.post("/cloud/{model_id}/test", response_model=CloudTestResult)
async def test_cloud_destination(
    model_id: str,
    request: Request,
    _session: Annotated[SessionRecord, Depends(_require_session)],
    _token: Annotated[str | None, Security(write_key)] = None,
) -> CloudTestResult:
    """Check key and model without sending any prompt: lists the models the key reaches."""
    provider = _broker(request).cloud_providers().get(model_id)
    if provider is None:
        return CloudTestResult(model_id="unknown", ok=False, problem="unknown_provider")
    if not provider.describe(model_id).key_available:
        return CloudTestResult(model_id=model_id, ok=False, problem="no_key")
    names = await provider.available_models(model_id)
    if not names:
        return CloudTestResult(model_id=model_id, ok=False, problem="unreachable")
    if provider.runtime_model is None:
        return CloudTestResult(
            model_id=model_id, ok=False, problem="no_model", models_available=len(names)
        )
    if provider.runtime_model not in names:
        return CloudTestResult(
            model_id=model_id, ok=False, problem="model_not_listed", models_available=len(names)
        )
    return CloudTestResult(model_id=model_id, ok=True, models_available=len(names))


def _not_found_cloud(request: Request) -> CloudDestinationsResponse:
    # Unknown model_id or malformed payload: do not reveal which; return the
    # current cloud destinations list so the UI can refresh its state.
    return _cloud_response(request)


def safe_invalid_request() -> JSONResponse:
    return _render(ErrorResponse(request_id=uuid4(), error_code=ErrorCode.INVALID_REQUEST))


def _is_owner(request: Request, session: SessionRecord) -> bool:
    store = _auth_store(request)
    return store is not None and store.owner_id() == session.user_id


def _optional_session(request: Request) -> SessionRecord | None:
    store = _auth_store(request)
    cookie = request.cookies.get(_SESSION_COOKIE)
    if store is None or not cookie:
        return None
    return store.authenticate(cookie)


@router.get("/auth/status", response_model=AuthStatusResponse)
async def auth_status(request: Request) -> AuthStatusResponse:
    store = _auth_store(request)
    has_users = store is not None and store.user_count() > 0
    return AuthStatusResponse(registration_open=not has_users, has_users=has_users)


@router.post("/auth/register", response_model=AuthUserResponse)
async def register(
    body: AuthCredentials,
    request: Request,
    _token: Annotated[str | None, Security(write_key)] = None,
) -> JSONResponse:
    store = _auth_store(request)
    if store is None:
        return _render(ErrorResponse(request_id=uuid4(), error_code=ErrorCode.UNAVAILABLE))
    # Anyone can create the first (owner) account; after that only the
    # signed-in owner can add accounts, so a visitor cannot sign themselves up.
    if store.user_count() > 0:
        caller = _optional_session(request)
        if caller is None or not _is_owner(request, caller):
            return _render(ErrorResponse(request_id=uuid4(), error_code=ErrorCode.POLICY_BLOCKED))
    try:
        user = store.register(body.username, body.password)
    except AuthError:
        return _render(ErrorResponse(request_id=uuid4(), error_code=ErrorCode.INVALID_REQUEST))
    conversations = _conversation_store(request)
    if conversations is not None and store.user_count() == 1:
        # History saved before accounts existed belongs to the first account.
        conversations.claim_unowned(user.user_id)
    return JSONResponse(
        AuthUserResponse(
            authenticated=False, user_id=user.user_id, username=user.username
        ).model_dump(mode="json", exclude_none=True),
        status_code=200,
    )


@router.post("/auth/login", response_model=AuthUserResponse)
async def login(
    body: AuthCredentials,
    request: Request,
    _token: Annotated[str | None, Security(write_key)] = None,
) -> JSONResponse:
    store = _auth_store(request)
    if store is None:
        return _render(ErrorResponse(request_id=uuid4(), error_code=ErrorCode.UNAVAILABLE))
    try:
        token, session = store.login(body.username, body.password)
    except AuthLockedError:
        return JSONResponse(
            ErrorResponse(request_id=uuid4(), error_code=ErrorCode.POLICY_BLOCKED).model_dump(
                mode="json", exclude_none=True
            ),
            status_code=429,
            headers={"Retry-After": "60"},
        )
    except AuthError:
        return _render(ErrorResponse(request_id=uuid4(), error_code=ErrorCode.POLICY_BLOCKED))
    response = JSONResponse(
        AuthUserResponse(
            authenticated=True,
            user_id=session.user_id,
            username=session.username,
            created_at=session.created_at,
            last_login_at=session.last_login_at,
            is_owner=store.owner_id() == session.user_id,
        ).model_dump(mode="json", exclude_none=True),
        status_code=200,
    )
    response.set_cookie(
        key=_SESSION_COOKIE,
        value=token,
        httponly=True,
        samesite="strict",
        max_age=7 * 24 * 3600,
    )
    return response


@router.post("/auth/logout", response_model=AuthUserResponse)
async def logout(
    request: Request,
    _token: Annotated[str | None, Security(write_key)] = None,
) -> JSONResponse:
    store = _auth_store(request)
    cookie = request.cookies.get(_SESSION_COOKIE)
    if store is not None and cookie:
        store.logout(cookie)
    response = JSONResponse(
        AuthUserResponse(authenticated=False).model_dump(mode="json", exclude_none=True),
        status_code=200,
    )
    response.delete_cookie(key=_SESSION_COOKIE, httponly=True, samesite="strict")
    return response


@router.get("/auth/me", response_model=AuthUserResponse)
async def current_user(request: Request) -> AuthUserResponse:
    store = _auth_store(request)
    cookie = request.cookies.get(_SESSION_COOKIE)
    if store is None or not cookie:
        return AuthUserResponse(authenticated=False)
    session = store.authenticate(cookie)
    if session is None:
        return AuthUserResponse(authenticated=False)
    return AuthUserResponse(
        authenticated=True,
        user_id=session.user_id,
        username=session.username,
        created_at=session.created_at,
        last_login_at=session.last_login_at,
        is_owner=store.owner_id() == session.user_id,
    )


@router.post("/auth/password", response_model=AuthUserResponse)
async def change_password(
    body: PasswordChangeRequest,
    request: Request,
    session: Annotated[SessionRecord, Depends(_require_session)],
    _token: Annotated[str | None, Security(write_key)] = None,
) -> JSONResponse:
    store = _auth_store(request)
    if store is None:
        return _render(ErrorResponse(request_id=uuid4(), error_code=ErrorCode.UNAVAILABLE))
    try:
        store.change_password(session.user_id, body.current_password, body.new_password)
    except AuthError:
        return _render(ErrorResponse(request_id=uuid4(), error_code=ErrorCode.POLICY_BLOCKED))
    return JSONResponse(
        AuthUserResponse(
            authenticated=True, user_id=session.user_id, username=session.username
        ).model_dump(mode="json", exclude_none=True),
        status_code=200,
    )


@router.get("/auth/state", response_model=WorkspaceState)
async def get_workspace_state(
    request: Request,
    session: Annotated[SessionRecord, Depends(_require_session)],
) -> WorkspaceState:
    store = _auth_store(request)
    return store.load_state(session.user_id) if store is not None else WorkspaceState()


@router.put("/auth/state", response_model=WorkspaceState)
async def put_workspace_state(
    body: WorkspaceState,
    request: Request,
    session: Annotated[SessionRecord, Depends(_require_session)],
    _token: Annotated[str | None, Security(write_key)] = None,
) -> WorkspaceState:
    store = _auth_store(request)
    if store is None:
        return body
    return store.save_state(session.user_id, body)


@router.get("/conversations-unclaimed", response_model=UnclaimedConversationsResponse)
async def unclaimed_conversations(
    request: Request,
    session: Annotated[SessionRecord, Depends(_require_session)],
) -> UnclaimedConversationsResponse:
    store = _conversation_store(request)
    if store is None or not _is_owner(request, session):
        return UnclaimedConversationsResponse(count=0)
    return UnclaimedConversationsResponse(count=len(store.unowned_ids()))


@router.post("/conversations-unclaimed/claim", response_model=UnclaimedConversationsResponse)
async def claim_conversations(
    request: Request,
    session: Annotated[SessionRecord, Depends(_require_session)],
    _token: Annotated[str | None, Security(write_key)] = None,
) -> UnclaimedConversationsResponse:
    """Owner only: adopt conversations saved before accounts existed."""
    store = _conversation_store(request)
    if store is None or not _is_owner(request, session):
        return UnclaimedConversationsResponse(count=0)
    return UnclaimedConversationsResponse(count=store.claim_unowned(session.user_id))


@router.get("/privacy/terms", response_model=MaskTermsResponse)
async def get_mask_terms(
    request: Request,
    session: Annotated[SessionRecord, Depends(_require_session)],
) -> MaskTermsResponse:
    store = _mask_terms(request)
    return MaskTermsResponse(
        terms=store.load(session.user_id) if store is not None else (),
        persisted=bool(store is not None and store.persisted),
    )


@router.put("/privacy/terms", response_model=MaskTermsResponse)
async def put_mask_terms(
    body: MaskTermsUpdate,
    request: Request,
    session: Annotated[SessionRecord, Depends(_require_session)],
    _token: Annotated[str | None, Security(write_key)] = None,
) -> JSONResponse:
    store = _mask_terms(request)
    if store is None:
        return _render(ErrorResponse(request_id=uuid4(), error_code=ErrorCode.UNAVAILABLE))
    try:
        saved = store.save(session.user_id, list(body.terms))
    except CustomTermError:
        # Never echo the rejected term back.
        return _render(ErrorResponse(request_id=uuid4(), error_code=ErrorCode.INVALID_REQUEST))
    return JSONResponse(
        MaskTermsResponse(terms=saved, persisted=store.persisted).model_dump(mode="json")
    )

