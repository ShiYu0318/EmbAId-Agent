import asyncio
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager, suppress
from pathlib import Path

from fastapi import FastAPI, HTTPException
from fastapi.responses import FileResponse

from . import events, retention
from .api.deps import CurrentUser
from .api.middleware import RateLimitMiddleware, SecurityHeadersMiddleware, SplitCORSMiddleware
from .config import get_settings
from .db.session import dispose_engine, migrate
from .ingestion.schedule import run_periodically
from .ingestion.status import recover_periodically
from .providers.checks import check_embedding_dimensions, embedding_check
from .providers.registry import provider_status
from .rag.evidence import gate_method
from .rag.rerank import warm_up as warm_up_reranker
from .search.factory import close_search_backend, prepare_search_backend

MIN_SECRET_LENGTH = 32

API_ROOT = Path(__file__).resolve().parents[1]


def widget_bundle() -> Path | None:
    """Find the built widget: explicit path, then the Docker image copy, then the monorepo."""
    configured = get_settings().widget_bundle_path
    candidates = [Path(configured)] if configured else []
    candidates += [
        API_ROOT / "static" / "widget.js",
        API_ROOT.parent / "widget" / "dist" / "widget.js",
    ]
    return next((path for path in candidates if path.is_file()), None)


@asynccontextmanager
async def lifespan(app: FastAPI) -> AsyncIterator[None]:
    await migrate()
    await prepare_search_backend()
    # Runs in the background so a slow or missing model provider never delays startup.
    check = asyncio.create_task(check_embedding_dimensions())
    recovery = asyncio.create_task(recover_periodically())
    schedule = asyncio.create_task(run_periodically())
    expiry = asyncio.create_task(retention.run_periodically())
    reranker = asyncio.create_task(warm_up_reranker())
    try:
        yield
    finally:
        for task in (check, recovery, schedule, expiry, reranker):
            task.cancel()
            with suppress(asyncio.CancelledError):
                await task
        await events.finish()
        await close_search_backend()
        await dispose_engine()


def verify_production_config() -> None:
    settings = get_settings()
    if not settings.is_production:
        return
    if (
        len(settings.jwt_secret) < MIN_SECRET_LENGTH
        or settings.jwt_secret == "change-me-in-production"
    ):
        raise RuntimeError("JWT_SECRET must be at least 32 characters in production")
    if "*" in settings.cors_origin_list:
        raise RuntimeError("CORS_ORIGINS must not be a wildcard in production")


def create_app() -> FastAPI:
    settings = get_settings()
    verify_production_config()

    app = FastAPI(
        title="EmbAId Agent API",
        version="0.1.0",
        docs_url="/docs" if settings.docs_enabled else None,
        redoc_url="/redoc" if settings.docs_enabled else None,
        openapi_url="/openapi.json" if settings.docs_enabled else None,
        lifespan=lifespan,
    )

    # The last one added runs first. CORS wraps the others, so a page can read a 429 as well.
    app.add_middleware(RateLimitMiddleware)
    app.add_middleware(SecurityHeadersMiddleware)
    app.add_middleware(
        SplitCORSMiddleware,
        dashboard_origins=settings.cors_origin_list,
    )

    if settings.sentry_dsn:
        import sentry_sdk

        sentry_sdk.init(dsn=settings.sentry_dsn, environment=settings.environment)

    register_routers(app)

    # Self-hosted installs serve the embeddable widget themselves, so an embed snippet only
    # ever points at the operator's own API and never at a third-party CDN.
    @app.get("/widget.js", tags=["system"], include_in_schema=False)
    async def widget_script() -> FileResponse:
        bundle = widget_bundle()
        if bundle is None:
            raise HTTPException(
                status_code=404,
                detail="widget.js has not been built: run `pnpm --filter @embaid/widget build`",
            )
        return FileResponse(
            bundle,
            media_type="application/javascript",
            headers={"Cache-Control": "public, max-age=300"},
        )

    # Public liveness probe: says nothing about how the deployment is configured.
    @app.get("/health", tags=["system"])
    async def health() -> dict[str, str]:
        return {"status": "ok"}

    @app.get("/v1/system/status", tags=["system"])
    async def system_status(user: CurrentUser) -> dict[str, object]:
        return {
            "status": "ok",
            "environment": settings.environment,
            "search_backend": settings.search_backend,
            "providers": provider_status(settings),
            "embeddings": embedding_check(),
            "evidence_check": gate_method(),
        }

    return app


def register_routers(app: FastAPI) -> None:
    from .api.routers import (
        analytics,
        api_keys,
        assets,
        auth,
        chat,
        contact_requests,
        conversations,
        documents,
        guest,
        knowledge_gaps,
        messages,
        page_chat,
        projects,
        quality,
        sources,
        webhooks,
    )

    for module in (
        auth,
        projects,
        api_keys,
        assets,
        sources,
        documents,
        chat,
        page_chat,
        guest,
        conversations,
        messages,
        knowledge_gaps,
        contact_requests,
        quality,
        analytics,
        webhooks,
    ):
        app.include_router(module.router)
    app.include_router(conversations.visitors)


app = create_app()
