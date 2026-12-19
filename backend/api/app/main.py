import asyncio
import logging
from contextlib import asynccontextmanager, suppress

import sentry_sdk
from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
from starlette.types import ASGIApp, Receive, Scope, Send

from app.api.v1 import (
    assets,
    assistant,
    auth,
    cache,
    ena,
    favorites,
    galaxy,
    genes,
    health,
    links,
    partner,
    saved_analyses,
    user,
    version,
    workflow_runs,
)
from app.core.config import get_settings
from app.core.dependencies import (
    get_asset_catalog,
    get_auth_service,
    get_cache_service,
    get_catalog_data,
    get_ena_service,
    get_gene_catalog_service,
    get_service_galaxy,
    get_sra_mirror_service,
    reset_all_services,
)
from app.core.mcp_rate_limit import MCPRateLimitMiddleware
from app.core.sentry import sentry_init_options
from app.db.session import close_db, init_db
from app.services import kmindex_notifier, turn_log
from app.services.galaxy_service import cancel_kmindex_index_refreshes
from app.services.mcp_server import create_mcp_server

logger = logging.getLogger(__name__)

MCP_MOUNT_PATH = "/api/v1/mcp"


async def warm_kmindex_indexes() -> None:
    """Fill the index-list cache before a reader needs it.

    Readers never wait on Galaxy for the list -- a miss serves the last good
    copy and refreshes behind it -- so this is what keeps that copy current
    across a restart, and the first visitor off the shipped fallback names on a
    brand-new deploy. It awaits the refresh itself rather than the read, which
    would only hand back the cached copy. A failure here costs nothing.
    """
    galaxy = get_service_galaxy()
    if not galaxy.is_available():
        return
    try:
        indexes = await galaxy.refresh_kmindex_indexes()
        if not indexes:
            logger.warning("Could not warm the kmindex index list: no answer")
            return
        logger.info("Warmed the kmindex index list: %d indexes", len(indexes))
    except Exception as e:
        # Never a reason to fail a boot. The search page still has the last
        # good answer, or the names shipped with the build.
        logger.warning("Could not warm the kmindex index list: %s", e)


class MCPPathNormalizeMiddleware:
    """Normalize MCP_MOUNT_PATH to MCP_MOUNT_PATH/ in ASGI scope to avoid 307
    redirects on POST."""

    def __init__(self, app: ASGIApp):
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] == "http" and scope.get("path") == MCP_MOUNT_PATH:
            # ASGI scopes shouldn't be mutated in place; pass a modified copy.
            scope = dict(scope)
            scope["path"] += "/"
            if scope.get("raw_path") is not None:
                scope["raw_path"] += b"/"
        await self.app(scope, receive, send)


class MCPSegmentNameMiddleware:
    """Name every MCP request after the mount in Sentry.

    A mounted app has no route for Sentry to name the request after, so it
    falls back to the full URL: host included, and a different name with and
    without the trailing slash. The tool or method is on the MCP span below.
    """

    def __init__(self, app: ASGIApp):
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        # Before, for errors reported during the request, and again after:
        # Sentry's Starlette hook names a request from the path below the
        # mount, so a GET to it matches the app's root route and becomes "/".
        self._name()
        try:
            await self.app(scope, receive, send)
        finally:
            self._name()

    @staticmethod
    def _name() -> None:
        sentry_sdk.get_current_scope().set_transaction_name(
            MCP_MOUNT_PATH, source="route"
        )


def create_app() -> FastAPI:
    """Build and return the fully configured FastAPI application.

    Used by uvicorn via --factory so that importing this module has no side
    effects (no Sentry init, no catalog loading, no MCP server construction).
    """
    settings = get_settings()

    if settings.SENTRY_DSN:
        sentry_sdk.init(
            dsn=settings.SENTRY_DSN,
            environment=settings.ENVIRONMENT,
            release=settings.APP_VERSION,
            **sentry_init_options(),
        )

    mcp = create_mcp_server(
        get_catalog_data(),
        get_ena_service(),
        sra_mirror=get_sra_mirror_service(),
        galaxy=get_service_galaxy(),
    )
    mcp_app = mcp.http_app(path="/", stateless_http=True)

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        async with mcp_app.lifespan(app):
            cache_service = get_cache_service()
            cleared = await cache_service.clear_caches()
            logger.info("Cleared %d cached response keys on startup", cleared)

            await init_db()

            # A live assistant with no durable log is the failure mode #1294
            # exists to prevent, and it's silent -- say so at boot.
            if settings.ASSISTANT_TURN_LOGGING_ENABLED and not settings.DATABASE_URL:
                logger.warning(
                    "Assistant turn logging is enabled but DATABASE_URL is unset; "
                    "conversations will not be recorded beyond the Redis session TTL"
                )

            if settings.SESSION_COOKIE_SECRET_EPHEMERAL:
                logger.warning(
                    "SESSION_COOKIE_SECRET is unset; using a generated one, so "
                    "assistant sessions lose their cookie binding on restart"
                )

            # Off the boot path on purpose: nothing here has to finish before
            # the app can serve, and a Galaxy that is slow to answer must not
            # hold up a restart.
            warm_task = asyncio.create_task(warm_kmindex_indexes())

            # Also off the boot path: a pinned gene snapshot downloads in the
            # background, and until it is ready only gene requests fail.
            gene_catalog = get_gene_catalog_service()
            gene_catalog.start()

            # Loaded now so a skipped manifest is logged at boot rather than
            # on the first asset request.
            get_asset_catalog()

            # Own the turn-log retention sweep and the Logan watcher (held-search
            # booking and email notifications) for the app's lifetime.
            async with turn_log.lifecycle(), kmindex_notifier.lifecycle():
                yield

            # Awaited, not just cancelled: a warm still mid-read when Redis and
            # the DB close behind it is how a shutdown ends in a pending-task
            # warning rather than a clean stop.
            warm_task.cancel()
            with suppress(asyncio.CancelledError):
                await warm_task
            await cancel_kmindex_index_refreshes()
            gene_catalog.close()

            auth_service = get_auth_service()
            await auth_service.close()
            await close_db()
            await cache_service.close()
            reset_all_services()
            logger.info("All services shut down")

    app = FastAPI(
        title="BRC Analytics API",
        version=settings.APP_VERSION,
        openapi_url="/api/v1/openapi.json",
        docs_url="/api/v1/docs",
        redoc_url="/api/v1/redoc",
        lifespan=lifespan,
    )

    app.add_middleware(
        CORSMiddleware,
        allow_origins=settings.CORS_ORIGINS,
        allow_credentials=True,
        allow_methods=["*"],
        allow_headers=["*"],
    )
    app.add_middleware(MCPPathNormalizeMiddleware)

    app.include_router(health.router, prefix="/api/v1", tags=["health"])
    app.include_router(cache.router, prefix="/api/v1/cache", tags=["cache"])
    app.include_router(version.router, prefix="/api/v1/version", tags=["version"])
    app.include_router(links.router, prefix="/api/v1", tags=["links"])
    app.include_router(genes.router, prefix="/api/v1/genes", tags=["genes"])
    app.include_router(assets.router, prefix=assets.ASSETS_PREFIX, tags=["assets"])
    app.include_router(ena.router, prefix="/api/v1/ena", tags=["ena"])
    app.include_router(galaxy.router, prefix="/api/v1/galaxy", tags=["galaxy"])
    app.include_router(assistant.router, prefix="/api/v1/assistant", tags=["assistant"])
    app.include_router(auth.router, prefix="/api/v1/auth", tags=["auth"])
    app.include_router(favorites.router, prefix="/api/v1/favorites", tags=["favorites"])
    app.include_router(
        saved_analyses.router,
        prefix="/api/v1/saved_analyses",
        tags=["saved_analyses"],
    )
    app.include_router(user.router, prefix="/api/v1/user", tags=["user"])
    if settings.PARTNER_API_ENABLED:
        app.include_router(
            partner.router, prefix=partner.PARTNER_PREFIX, tags=["partner"]
        )
        app.middleware("http")(partner.add_sunset_header)
    app.include_router(
        workflow_runs.router,
        prefix="/api/v1/workflow_runs",
        tags=["workflow_runs"],
    )

    app.mount(MCP_MOUNT_PATH, MCPSegmentNameMiddleware(MCPRateLimitMiddleware(mcp_app)))

    @app.get("/")
    async def root():
        return {"message": "BRC Analytics API", "version": settings.APP_VERSION}

    return app
