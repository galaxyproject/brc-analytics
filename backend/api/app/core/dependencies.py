import logging
from datetime import datetime, timezone
from functools import lru_cache
from pathlib import Path
from typing import Optional

from fastapi import Cookie, Depends, Header, HTTPException, Request
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.cache import CacheService
from app.core.config import (
    GENE_ALIGNMENTS_PIN_PATH,
    GENE_SNAPSHOT_PIN_PATH,
    get_settings,
)
from app.core.galaxy_credential import GalaxyCredential
from app.core.partner_keys import Partner, match_partner_key
from app.core.rate_limit import RateLimiter
from app.db.crud import get_user_by_keycloak_sub
from app.db.models import User
from app.db.session import get_db_session
from app.models.user_data import UserMeResponse
from app.services.asset_catalog import AssetCatalog
from app.services.assistant_agent import AssistantAgent
from app.services.auth_service import COOKIE_NAME, AuthService
from app.services.bionym_graphs import BIONYM_GRAPHS_DIR, BionymGraphStore
from app.services.catalog_data import CatalogData
from app.services.ena_service import ENAService
from app.services.galaxy_service import GalaxyService
from app.services.gene_alignments import GeneAlignmentService
from app.services.gene_catalog import GeneCatalogService
from app.services.session_service import SessionService
from app.services.sra_mirror import SRAMirrorService

logger = logging.getLogger(__name__)


@lru_cache(maxsize=1)
def get_auth_service() -> AuthService:
    settings = get_settings()
    service = AuthService(settings.REDIS_URL)
    logger.info("Auth service initialized (singleton)")
    return service


@lru_cache(maxsize=1)
def get_cache_service() -> CacheService:
    settings = get_settings()
    return CacheService(settings.REDIS_URL)


def get_session_service() -> SessionService:
    """Assistant sessions and their browser bindings, without the assistant agent.

    For callers outside the assistant -- logout -- that must keep working
    when the agent can't be built.
    """
    return SessionService(get_cache_service())


@lru_cache(maxsize=1)
def get_catalog_data() -> CatalogData:
    settings = get_settings()
    return CatalogData(settings.CATALOG_PATH)


@lru_cache(maxsize=1)
def get_ena_service() -> ENAService:
    cache = get_cache_service()
    service = ENAService(cache)
    logger.info("ENA service initialized (singleton)")
    return service


@lru_cache(maxsize=1)
def get_sra_mirror_service() -> Optional[SRAMirrorService]:
    settings = get_settings()
    if not settings.SRA_MIRROR_PATH:
        logger.info("SRA_MIRROR_PATH not set -- SRA mirror service disabled")
        return None
    service = SRAMirrorService(settings.SRA_MIRROR_PATH)
    logger.info(
        f"SRA mirror service initialized (singleton), available: {service.is_available()}"
    )
    return service


@lru_cache(maxsize=1)
def get_gene_catalog_service() -> GeneCatalogService:
    settings = get_settings()
    if settings.GENE_SNAPSHOT_PATH:
        return GeneCatalogService.local(
            settings.GENE_SNAPSHOT_PATH, settings.FRONTEND_URL
        )
    return GeneCatalogService.pinned(
        GENE_SNAPSHOT_PIN_PATH, Path(settings.GENE_SNAPSHOT_DIR), settings.FRONTEND_URL
    )


@lru_cache(maxsize=1)
def get_gene_alignments() -> GeneAlignmentService:
    settings = get_settings()
    if settings.GENE_ALIGNMENTS_PATH:
        return GeneAlignmentService.local(
            settings.GENE_ALIGNMENTS_PATH, GENE_ALIGNMENTS_PIN_PATH
        )
    return GeneAlignmentService.pinned(
        GENE_ALIGNMENTS_PIN_PATH, Path(settings.GENE_SNAPSHOT_DIR)
    )


@lru_cache(maxsize=1)
def get_bionym_graphs() -> BionymGraphStore:
    return BionymGraphStore(BIONYM_GRAPHS_DIR)


@lru_cache(maxsize=1)
def get_asset_catalog() -> AssetCatalog:
    return AssetCatalog.load()


@lru_cache(maxsize=1)
def get_service_galaxy() -> GalaxyService:
    """The assistant's and MCP server's Galaxy service, on the service
    credential, one per process.

    Not the router's: /api/v1/galaxy/* builds a GalaxyService per request
    with the signed-in user's credential so searches run as them. The
    assistant only reads -- the job-id-keyed aggregate in Redis, and job
    status -- and neither needs a user's token. Keep this out of any
    Depends() on a galaxy route.
    """
    service = GalaxyService(
        get_cache_service(), sra_mirror=get_sra_mirror_service(), credential=None
    )
    logger.info(
        "Service Galaxy client initialized (singleton), available: "
        f"{service.is_available()}"
    )
    return service


@lru_cache(maxsize=1)
def get_assistant_agent() -> AssistantAgent:
    cache = get_cache_service()
    sra_mirror = get_sra_mirror_service()
    agent = AssistantAgent(cache, sra_mirror=sra_mirror, galaxy=get_service_galaxy())
    logger.info(
        f"Assistant agent initialized (singleton), available: {agent.is_available()}"
    )
    return agent


@lru_cache(maxsize=1)
def get_rate_limiter() -> RateLimiter:
    cache = get_cache_service()
    settings = get_settings()
    limiter = RateLimiter(
        cache=cache,
        requests=settings.RATE_LIMIT_REQUESTS,
        window=settings.RATE_LIMIT_WINDOW,
    )
    logger.info(
        f"Rate limiter initialized: {settings.RATE_LIMIT_REQUESTS} "
        f"requests per {settings.RATE_LIMIT_WINDOW}s"
    )
    return limiter


@lru_cache(maxsize=1)
def get_submit_rate_limiter() -> RateLimiter:
    cache = get_cache_service()
    settings = get_settings()
    limiter = RateLimiter(
        cache=cache,
        requests=settings.SUBMIT_RATE_LIMIT_REQUESTS,
        window=settings.SUBMIT_RATE_LIMIT_WINDOW,
        namespace="ratelimit:submit",
    )
    logger.info(
        f"Submit rate limiter initialized: {settings.SUBMIT_RATE_LIMIT_REQUESTS} "
        f"submissions per {settings.SUBMIT_RATE_LIMIT_WINDOW}s"
    )
    return limiter


@lru_cache(maxsize=1)
def get_user_submit_rate_limiter() -> RateLimiter:
    cache = get_cache_service()
    settings = get_settings()
    return RateLimiter(
        cache=cache,
        requests=settings.SUBMIT_RATE_LIMIT_USER_REQUESTS,
        window=settings.SUBMIT_RATE_LIMIT_WINDOW,
        namespace="ratelimit:submit-user",
    )


async def check_rate_limit(request: Request) -> dict:
    rate_limiter = get_rate_limiter()
    return await rate_limiter.check(request)


async def get_optional_current_user(
    brc_session: str | None = Cookie(default=None, alias=COOKIE_NAME),
    auth: AuthService = Depends(get_auth_service),
) -> UserMeResponse | None:
    if not brc_session:
        return None

    user_info = await auth.get_user_info(brc_session)
    if not user_info:
        return None

    return UserMeResponse.model_validate(user_info)


async def get_galaxy_credential(
    brc_session: str | None = Cookie(default=None, alias=COOKIE_NAME),
    auth: AuthService = Depends(get_auth_service),
) -> GalaxyCredential | None:
    """Resolve which credential Galaxy calls should use for this request.

    A logged-in user's own bearer token wins; the shared service-account key
    is the anonymous fallback; None means Galaxy endpoints are disabled.
    """
    if brc_session:
        try:
            token = await auth.get_valid_access_token(brc_session)
        except Exception as e:
            # A session-store or IdP blip must not take down an
            # anonymous-capable route -- degrade to the service key. The
            # exception type is the only clue that this happened at all,
            # since the request then succeeds as an anonymous one.
            logger.warning(
                "Session token lookup failed (%s); using service credential",
                type(e).__name__,
            )
            token = None
        if token:
            claims = auth.decode_token_claims(token)
            if claims.get("sub"):
                return GalaxyCredential(
                    kind="user",
                    secret=token,
                    preferred_username=claims.get("preferred_username"),
                    user_sub=claims["sub"],
                )
    settings = get_settings()
    if settings.GALAXY_API_KEY:
        return GalaxyCredential(kind="service", secret=settings.GALAXY_API_KEY)
    return None


async def check_submit_rate_limit(
    request: Request,
    credential: GalaxyCredential | None = Depends(get_galaxy_credential),
) -> dict:
    """Rate limit for endpoints that launch Galaxy jobs.

    Applied on top of check_rate_limit, not instead of it -- the general
    budget still bounds request volume, this one bounds compute. Signed-in
    users get their own per-user budget; anonymous traffic shares the
    per-IP pool exactly as before.
    """
    if credential is not None and credential.kind == "user":
        return await get_user_submit_rate_limiter().check(
            request, principal=credential.user_sub
        )
    return await get_submit_rate_limiter().check(request)


@lru_cache(maxsize=1)
def get_partner_rate_limiter() -> RateLimiter:
    settings = get_settings()
    return RateLimiter(
        cache=get_cache_service(),
        requests=settings.PARTNER_RATE_LIMIT_REQUESTS,
        window=settings.RATE_LIMIT_WINDOW,
        namespace="ratelimit:partner",
    )


@lru_cache(maxsize=1)
def get_partner_submit_rate_limiter() -> RateLimiter:
    settings = get_settings()
    return RateLimiter(
        cache=get_cache_service(),
        requests=settings.PARTNER_SUBMIT_RATE_LIMIT_REQUESTS,
        window=settings.SUBMIT_RATE_LIMIT_WINDOW,
        namespace="ratelimit:partner-submit",
    )


async def get_partner(
    request: Request,
    x_api_key: str | None = Header(default=None, alias="X-API-Key"),
) -> Partner:
    """Authenticate a partner API call and charge it to the partner's budget.

    Past the sunset date every call is 410, key or not -- that is what keeps a
    temporary API temporary.
    """
    partner = authenticate_partner_key(x_api_key)
    await get_partner_rate_limiter().check(request, principal=partner.partner_id)
    return partner


def authenticate_partner_key(x_api_key: str | None) -> Partner:
    """The partner a key belongs to, without charging any budget.

    Raises 410 past the sunset date and 401 for a missing or unknown key.
    """
    settings = get_settings()
    sunset = settings.PARTNER_API_SUNSET
    if sunset is not None and datetime.now(timezone.utc) >= sunset:
        raise HTTPException(status_code=410, detail="The partner API has been retired")
    partner = match_partner_key(x_api_key, settings.PARTNER_API_KEYS)
    if partner is None:
        raise HTTPException(status_code=401, detail="Invalid or missing API key")
    return partner


async def check_partner_submit_rate_limit(
    request: Request, partner: Partner = Depends(get_partner)
) -> dict:
    """The partner's submit budget, on top of its general one."""
    return await get_partner_submit_rate_limiter().check(
        request, principal=partner.partner_id
    )


async def get_current_user(
    current_user: UserMeResponse | None = Depends(get_optional_current_user),
) -> UserMeResponse:
    if current_user is None:
        raise HTTPException(status_code=401, detail="Not authenticated")
    return current_user


async def get_current_user_db(
    current_user: UserMeResponse = Depends(get_current_user),
    session: AsyncSession = Depends(get_db_session),
) -> User:
    user = await get_user_by_keycloak_sub(session, current_user.sub)
    if user is None:
        raise HTTPException(
            status_code=503, detail="Authenticated user is not provisioned"
        )
    return user


async def get_optional_current_user_db(
    current_user: UserMeResponse | None = Depends(get_optional_current_user),
    session: AsyncSession = Depends(get_db_session),
) -> User | None:
    if current_user is None:
        return None
    return await get_user_by_keycloak_sub(session, current_user.sub)


def reset_cache_service() -> None:
    get_cache_service.cache_clear()


def reset_all_services() -> None:
    get_auth_service.cache_clear()
    get_cache_service.cache_clear()
    get_catalog_data.cache_clear()
    get_ena_service.cache_clear()
    get_sra_mirror_service.cache_clear()
    get_gene_catalog_service.cache_clear()
    get_gene_alignments.cache_clear()
    get_bionym_graphs.cache_clear()
    get_asset_catalog.cache_clear()
    get_service_galaxy.cache_clear()
    get_assistant_agent.cache_clear()
    get_rate_limiter.cache_clear()
    get_submit_rate_limiter.cache_clear()
    get_user_submit_rate_limiter.cache_clear()
    get_partner_rate_limiter.cache_clear()
    get_partner_submit_rate_limiter.cache_clear()
