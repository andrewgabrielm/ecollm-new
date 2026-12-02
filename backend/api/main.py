"""FastAPI application factory; importing this module starts nothing."""

from collections.abc import AsyncIterator, Mapping
from contextlib import asynccontextmanager
from os import environ
from pathlib import Path

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from starlette.exceptions import HTTPException
from starlette.middleware.cors import CORSMiddleware
from starlette.responses import JSONResponse

from backend.api.model_routes import model_router
from backend.api.routes import router, safe_invalid_request
from backend.api.security import ApiSettings, LocalApiBoundary
from backend.broker.lightgbm_router import LightGBMRouter
from backend.broker.orchestrator import (
    ChatOrchestrator,
    attach_cloud_destination,
    build_mock_broker,
    build_real_broker,
)
from backend.cache.exact_cache import ExactCache
from backend.config.loader import load_settings
from backend.model_management.candidates import effective_catalog
from backend.paths import data_root
from backend.profiles.profile_store import ProfileStore
from backend.storage.auth import AuthStore
from backend.storage.cloud_credentials import CloudCredentialStore
from backend.storage.cloud_destinations import CloudDestinationStore
from backend.storage.connection import LocalDatabase
from backend.storage.conversations import ConversationStore
from backend.storage.mask_terms import MaskTermStore
from backend.telemetry import TelemetryStore


def create_app(
    *,
    broker: ChatOrchestrator | None = None,
    settings: ApiSettings | None = None,
    environment: Mapping[str, str] | None = None,
    db: LocalDatabase | None = None,
) -> FastAPI:
    security = (
        ApiSettings.from_environment(environment)
        if settings is None
        else ApiSettings.model_validate(
            {**settings.model_dump(warnings=False), "write_token": settings.write_token}
        )
    )
    if db is None:
        db = LocalDatabase()
        db.migrate()
    profile_store = ProfileStore(db)
    cache = ExactCache(db)
    telemetry_store = TelemetryStore(db)
    conversation_store = ConversationStore(db)
    destination_store = CloudDestinationStore(db)
    auth_store = AuthStore(db)
    credential_store = CloudCredentialStore(db)

    router_root = data_root() / "routers"
    learned_router = LightGBMRouter.from_root(router_root)
    real_requested = broker is None and not load_settings(environment).mock_mode
    if broker is None and not real_requested:
        broker = build_mock_broker(router=learned_router)
    if broker is not None:
        if cache is not None and broker._cache is None:
            broker._cache = cache
        if profile_store is not None:
            broker.update_preferences(profile_store.load())
    service = broker

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        active = service
        if real_requested:
            source = environ if environment is None else environment
            store = Path(source["MODEL_STORE"]).expanduser() if source.get("MODEL_STORE") else None
            active = await build_real_broker(
                catalog=effective_catalog(db),
                endpoint=source.get("OLLAMA_ENDPOINT") or "http://127.0.0.1:11434",
                model_store=store,
            )
            active._router = learned_router
            if cache is not None and active._cache is None:
                active._cache = cache
            if profile_store is not None:
                active.update_preferences(profile_store.load())
            app.state.broker = active
        # Owner-added destinations are reattached here so they survive a restart;
        # each row is re-validated by the store before it is wired.
        if active is not None and destination_store is not None:
            for saved in destination_store.list():
                try:
                    attach_cloud_destination(active, saved)
                except ValueError:
                    continue
        # Restore each destination's chosen model and any key the owner chose
        # to remember (decrypted from the OS user secret store).
        if active is not None:
            stored = credential_store.settings()
            for model_id, provider in active.cloud_providers().items():
                remembered = stored.get(model_id)
                if remembered is None:
                    continue
                try:
                    if remembered.runtime_model:
                        provider.set_runtime_model(remembered.runtime_model)
                    if remembered.key_remembered:
                        key = credential_store.load_key(model_id)
                        if key:
                            provider.set_api_key(key, source="stored")
                except ValueError:
                    continue
        try:
            yield
        finally:
            if active is not None:
                await active.aclose()

    app = FastAPI(
        title="Adaptive Local-First Broker",
        version="0.1.0",
        debug=False,
        docs_url=None,
        redoc_url=None,
        lifespan=lifespan,
        description=(
            "Single-worker loopback API. Default factory uses synthetic mocks only. "
            "Exact cache opt-in via preferences."
        ),
    )
    app.state.broker = service
    app.state.profile_store = profile_store
    app.state.cache = cache
    app.state.telemetry = telemetry_store
    app.state.conversations = conversation_store
    app.state.cloud_destinations = destination_store
    app.state.auth = auth_store
    app.state.cloud_credentials = credential_store
    app.state.database = db
    app.state.mask_terms = MaskTermStore(db)
    app.include_router(router)
    app.include_router(model_router)

    @app.exception_handler(RequestValidationError)
    async def validation_error(request: Request, exc: RequestValidationError) -> JSONResponse:
        return safe_invalid_request()

    @app.exception_handler(HTTPException)
    async def http_error(request: Request, exc: HTTPException) -> JSONResponse:
        response = safe_invalid_request()
        response.status_code = exc.status_code
        return response

    app.add_middleware(
        CORSMiddleware,
        allow_origins=list(security.origins),
        allow_methods=["GET", "POST", "PUT", "DELETE"],
        allow_headers=["Content-Type", "X-Local-Token"],
        allow_credentials=False,
    )
    app.add_middleware(LocalApiBoundary, settings=security)
    return app
