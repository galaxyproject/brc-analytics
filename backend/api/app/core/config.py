import os
import re
import secrets
from functools import lru_cache
from pathlib import Path
from typing import List, Literal
from urllib.parse import urlsplit

from dotenv import load_dotenv

from app.core.partner_keys import parse_partner_keys, parse_sunset

NarrowingMode = Literal["off", "tool"]


def parse_narrowing_mode(raw: str | None) -> NarrowingMode:
    """LOGAN_NARROWING_MODE as the server will act on it. Case and spacing
    don't matter, and unset or empty is "off".

    @raises ValueError: on anything else, so a typo stops startup instead of
        quietly running as "off".
    """
    mode = (raw or "").strip().lower() or "off"
    if mode == "off":
        return "off"
    if mode == "tool":
        return "tool"
    raise ValueError(f"LOGAN_NARROWING_MODE must be off or tool, got {raw!r}")


# Load environment variables from .env file
load_dotenv()

# Environment names that count as "developer machine" -- looser defaults
# (CORS wildcards allowed, Secure cookie flag off, etc.). Anything else is
# treated as deployed and must opt into the safe behavior.
DEV_ENVIRONMENTS = frozenset({"local", "dev", "development"})

# NOTIFY_FROM: a bare address, or "Name <address>".
_ADDR = r"[^@\s<>]+@[^@\s<>]+\.[^@\s<>]+"
_SENDER = re.compile(rf"^(?:{_ADDR}|[^<>@]*[^<>@\s][^<>@]*<{_ADDR}>)$")

# Cookie identifying the browser that assistant sessions are bound to.
# Module-level so importing it skips Settings instantiation.
BROWSER_COOKIE_NAME = "brc_assistant_browser"

# Which gene snapshot this release serves (see app/services/gene_snapshot.py).
GENE_SNAPSHOT_PIN_PATH = (
    Path(__file__).resolve().parents[1] / "data" / "genes" / "snapshot-pin.json"
)
GENE_ALIGNMENTS_PIN_PATH = GENE_SNAPSHOT_PIN_PATH.with_name("alignments-pin.json")


class Settings:
    """Application settings loaded from environment variables."""

    def __init__(self):
        # Application
        self.APP_VERSION: str = os.getenv("APP_VERSION", "0.19.0")

        # Redis settings
        self.REDIS_URL: str = os.getenv("REDIS_URL", "redis://localhost:6379/0")

        # AI/LLM settings (OpenAI or compatible APIs)
        self.AI_API_KEY: str = os.getenv("AI_API_KEY", os.getenv("OPENAI_API_KEY", ""))
        self.AI_PRIMARY_MODEL: str = os.getenv(
            "AI_PRIMARY_MODEL", "gpt-4-turbo-preview"
        )
        self.AI_SECONDARY_MODEL: str = os.getenv(
            "AI_SECONDARY_MODEL",
            os.getenv("AI_PRIMARY_MODEL", "gpt-4-turbo-preview"),
        )
        self.AI_API_BASE_URL: str = os.getenv("AI_API_BASE_URL", "")
        self.AI_SKIP_SSL_VERIFY: bool = (
            os.getenv("AI_SKIP_SSL_VERIFY", "false").lower() == "true"
        )
        # How the state EXTRACTOR emits its structured output. The reply is a
        # separate plain-text call; a focused second call extracts the tracker
        # snapshot.
        # The eval showed MiniMax on TACC only post-hoc-validates json_schema
        # (drifts to prose -> 400) but follows a prompted JSON instruction, while
        # Anthropic honors tool output -- so the mode is provider-dependent.
        #   auto (default): prompted for OpenAI-compatible endpoints, tool for
        #                   Anthropic.
        #   native | tool | prompted: force a specific pydantic-ai output mode.
        self.ASSISTANT_OUTPUT_MODE: str = os.getenv(
            "ASSISTANT_OUTPUT_MODE", "auto"
        ).lower()

        # Database settings -- required for persistent user data (favorites,
        # saved analyses, workflow runs). Anonymous / non-persistent flows
        # don't touch the DB.
        self.DATABASE_URL: str = os.getenv("DATABASE_URL", "")
        self.DATABASE_ECHO: bool = os.getenv("DATABASE_ECHO", "false").lower() == "true"
        self.DATABASE_POOL_SIZE: int = int(os.getenv("DATABASE_POOL_SIZE", "5"))
        self.DATABASE_MAX_OVERFLOW: int = int(os.getenv("DATABASE_MAX_OVERFLOW", "10"))
        # Off by default so prod deploys retain explicit migration control.
        # Enable for local/dev/CI where a one-shot upgrade-on-startup is convenient.
        self.RUN_MIGRATIONS_ON_STARTUP: bool = (
            os.getenv("RUN_MIGRATIONS_ON_STARTUP", "false").lower() == "true"
        )

        # Durable per-turn assistant logging (#1294). Requires DATABASE_URL --
        # without it there is no sink and the write is skipped.
        self.ASSISTANT_TURN_LOGGING_ENABLED: bool = (
            os.getenv("ASSISTANT_TURN_LOGGING_ENABLED", "true").lower() == "true"
        )
        self.ASSISTANT_TURN_LOG_RETENTION_DAYS: int = int(
            os.getenv("ASSISTANT_TURN_LOG_RETENTION_DAYS", "90")
        )
        # The sweep runs in-app so the 90-day deletion the UI promises doesn't
        # depend on someone installing a cron job. Disabling it is an explicit
        # choice to stop honouring that notice, and it warns when you do.
        self.ASSISTANT_TURN_LOG_PURGE_ENABLED: bool = (
            os.getenv("ASSISTANT_TURN_LOG_PURGE_ENABLED", "true").lower() == "true"
        )
        self.ASSISTANT_TURN_LOG_PURGE_INTERVAL_HOURS: float = float(
            os.getenv("ASSISTANT_TURN_LOG_PURGE_INTERVAL_HOURS", "6")
        )
        # The write is awaited in the request, so this is the cap on what a
        # slow database can add to a turn. Kept low for that reason.
        self.ASSISTANT_TURN_LOG_TIMEOUT_SECONDS: float = float(
            os.getenv("ASSISTANT_TURN_LOG_TIMEOUT_SECONDS", "2.0")
        )
        # Tool returns are unbounded -- a broad query_catalog call can serialize
        # to a lot of JSON. Cap the stored transcript so one row can't bloat the
        # table, WAL, and backups; transcript_truncated records when it bit.
        self.ASSISTANT_TURN_LOG_MAX_TRANSCRIPT_BYTES: int = int(
            os.getenv("ASSISTANT_TURN_LOG_MAX_TRANSCRIPT_BYTES", "65536")
        )
        # Conversation auto-save is awaited in the request too, so a hung
        # database would delay a reply the user has already earned. Same shape
        # and reasoning as the turn-log cap above.
        self.ASSISTANT_AUTOSAVE_TIMEOUT_SECONDS: float = float(
            os.getenv("ASSISTANT_AUTOSAVE_TIMEOUT_SECONDS", "2.0")
        )

        # ENA API settings
        self.ENA_API_BASE: str = os.getenv(
            "ENA_API_BASE", "https://www.ebi.ac.uk/ena/portal/api"
        )

        # CORS settings. Strip per-entry so "https://a.com, https://b.com"
        # (with a space after the comma) doesn't end up handing CORSMiddleware
        # " https://b.com", which wouldn't match a real Origin header.
        self.CORS_ORIGINS: List[str] = [
            o.strip()
            for o in os.getenv("CORS_ORIGINS", "http://localhost:3000").split(",")
            if o.strip()
        ]
        # Reject CORS wildcards outside local/dev. With unauthenticated
        # endpoints, allow_origins=* lets any site initiate chats from a
        # victim's IP. DEV_ENVIRONMENTS tolerates wildcards for ergonomics.
        if any(o == "*" for o in self.CORS_ORIGINS):
            env = os.getenv("ENVIRONMENT", "development").lower()
            if env not in DEV_ENVIRONMENTS:
                raise ValueError(
                    f"CORS_ORIGINS=* is not allowed in ENVIRONMENT={env!r}; "
                    "set explicit origins instead."
                )

        # Sentry
        self.SENTRY_DSN: str = os.getenv("SENTRY_DSN", "")

        # Logging
        self.LOG_LEVEL: str = os.getenv("LOG_LEVEL", "INFO")

        # Environment
        self.ENVIRONMENT: str = os.getenv("ENVIRONMENT", "development")

        # Rate limiting
        self.RATE_LIMIT_REQUESTS: int = int(os.getenv("RATE_LIMIT_REQUESTS", "100"))
        self.RATE_LIMIT_WINDOW: int = int(os.getenv("RATE_LIMIT_WINDOW", "60"))

        # Job submission is rate limited far more tightly than ordinary reads.
        # Searches themselves are short; the cost lands on the Galaxy service
        # account every anonymous search runs in, its quota and its queue. The
        # budget counts per caller (IP, or account when signed in), so it caps
        # what one caller can queue there, which the general budget (100/min)
        # would not. It doesn't cap the account's total -- many IPs still add
        # up -- and it fails open if Redis errors. Deployments set their own
        # numbers; these defaults are the conservative end.
        self.SUBMIT_RATE_LIMIT_REQUESTS: int = int(
            os.getenv("SUBMIT_RATE_LIMIT_REQUESTS", "5")
        )
        self.SUBMIT_RATE_LIMIT_WINDOW: int = int(
            os.getenv("SUBMIT_RATE_LIMIT_WINDOW", "3600")
        )

        # Per-user submit budget for signed-in users. Roomier than the anonymous
        # pool: an authenticated user is accountable, and Galaxy's own per-user
        # quotas are the real backstop.
        self.SUBMIT_RATE_LIMIT_USER_REQUESTS: int = int(
            os.getenv("SUBMIT_RATE_LIMIT_USER_REQUESTS", "20")
        )

        # Partner API, for an external service running Logan searches through
        # us. Off unless enabled, and refuses to start enabled without keys
        # or a sunset date: the date is what makes it temporary.
        self.PARTNER_API_ENABLED: bool = os.getenv(
            "PARTNER_API_ENABLED", "false"
        ).lower() in ("1", "true", "yes")
        self.PARTNER_API_KEYS = parse_partner_keys(os.getenv("PARTNER_API_KEYS", ""))
        self.PARTNER_API_SUNSET = parse_sunset(os.getenv("PARTNER_API_SUNSET", ""))
        # Stops new submissions while status and results keep answering, so
        # jobs already running can be collected.
        self.PARTNER_SUBMIT_PAUSED: bool = os.getenv(
            "PARTNER_SUBMIT_PAUSED", "false"
        ).lower() in ("1", "true", "yes")
        # Per partner. Submits share SUBMIT_RATE_LIMIT_WINDOW (an hour);
        # everything else shares RATE_LIMIT_WINDOW (a minute), and is roomier
        # than the per-IP default because partners poll from one server.
        self.PARTNER_SUBMIT_RATE_LIMIT_REQUESTS: int = int(
            os.getenv("PARTNER_SUBMIT_RATE_LIMIT_REQUESTS", "60")
        )
        self.PARTNER_RATE_LIMIT_REQUESTS: int = int(
            os.getenv("PARTNER_RATE_LIMIT_REQUESTS", "300")
        )
        if self.PARTNER_API_ENABLED and not self.PARTNER_API_KEYS:
            raise ValueError("PARTNER_API_ENABLED needs at least one PARTNER_API_KEYS")
        if self.PARTNER_API_ENABLED and self.PARTNER_API_SUNSET is None:
            raise ValueError("PARTNER_API_ENABLED needs a PARTNER_API_SUNSET date")

        # Trust X-Forwarded-For for client identification (rate limiting,
        # etc.). Only enable when behind a proxy that strips/rewrites the
        # header itself -- otherwise clients can spoof IPs.
        self.TRUST_PROXY_HEADERS: bool = os.getenv(
            "TRUST_PROXY_HEADERS", "false"
        ).lower() in ("1", "true", "yes")

        # Keys the browser bindings that let a browser use an assistant session
        # (app/core/session_signing.py); continuing, reading or deleting a
        # session requires one.
        self.SESSION_COOKIE_SECRET: str = os.getenv("SESSION_COOKIE_SECRET", "")

        # Deployed environments must configure the secret: a generated one
        # changes on every restart, dropping every session's binding.
        if (
            not self.SESSION_COOKIE_SECRET
            and self.ENVIRONMENT.lower() not in DEV_ENVIRONMENTS
        ):
            raise ValueError(
                f"SESSION_COOKIE_SECRET must be set when ENVIRONMENT={self.ENVIRONMENT!r}; "
                "a generated one would not survive a restart."
            )
        # Generated rather than left empty so binding can't be switched off by
        # omission -- a server that inherited ENVIRONMENT=development used to
        # run unbound. Fine for one dev process; sessions started before a
        # restart lose access to their cookie.
        self.SESSION_COOKIE_SECRET_EPHEMERAL: bool = not self.SESSION_COOKIE_SECRET
        if self.SESSION_COOKIE_SECRET_EPHEMERAL:
            self.SESSION_COOKIE_SECRET = secrets.token_urlsafe(48)

        # Catalog path
        self.CATALOG_PATH: str = os.getenv("CATALOG_PATH", "/catalog/output")

        # SRA-DuckDB mirror. Empty path disables the assistant's SRA tools.
        self.SRA_MIRROR_PATH: str = os.getenv("SRA_MIRROR_PATH", "")

        # Set only on a developer's machine: a local gene snapshot to serve.
        # Unset, the pinned one is downloaded into GENE_SNAPSHOT_DIR.
        self.GENE_SNAPSHOT_PATH: str = os.getenv("GENE_SNAPSHOT_PATH", "")
        self.GENE_SNAPSHOT_DIR: str = os.getenv("GENE_SNAPSHOT_DIR", "/data/genes")
        # A local ZIP of gene alignments; unset, the pinned one is downloaded.
        self.GENE_ALIGNMENTS_PATH: str = os.getenv("GENE_ALIGNMENTS_PATH", "")

        # Where a kmindex search's full, mirror-enriched match set is written
        # so it can be downloaded afterwards. Empty path disables the export
        # entirely: nothing is materialized, the results advertise no download
        # and the endpoint 404s. Must be writable, unlike SRA_MIRROR_PATH.
        self.KMINDEX_EXPORT_DIR: str = os.getenv("KMINDEX_EXPORT_DIR", "")

        # Emailing a Logan searcher when their search finishes, through Resend.
        # Off unless DATABASE_URL, RESEND_API_KEY, NOTIFY_FROM and
        # NOTIFY_RESULT_URLS are all set.
        self.RESEND_API_KEY: str = os.getenv("RESEND_API_KEY", "")
        self.NOTIFY_FROM: str = os.getenv("NOTIFY_FROM", "")
        # Where an email's link points, one results-URL prefix ending in job=
        # per site, the first being the default for a request from anywhere
        # else. There are two only because Logan Search is served both as
        # brc-analytics.org/logan-search and as logan.brc-analytics.org, with
        # different routes; once those are unified into one site this
        # collapses to a single entry.
        self.NOTIFY_RESULT_URLS: list[str] = [
            url.strip()
            for url in os.getenv("NOTIFY_RESULT_URLS", "").split(",")
            if url.strip()
        ]
        self.NOTIFY_INTERVAL_SECONDS: float = float(
            os.getenv("NOTIFY_INTERVAL_SECONDS", "60")
        )
        # A search still queued after this long gets one last email and is
        # no longer watched.
        self.NOTIFY_WATCH_DAYS: int = int(os.getenv("NOTIFY_WATCH_DAYS", "7"))
        self.NOTIFY_RETENTION_DAYS: int = int(os.getenv("NOTIFY_RETENTION_DAYS", "30"))
        self.NOTIFY_ADDRESS_DAILY_CAP: int = int(
            os.getenv("NOTIFY_ADDRESS_DAILY_CAP", "10")
        )
        self.NOTIFY_IP_DAILY_CAP: int = int(os.getenv("NOTIFY_IP_DAILY_CAP", "20"))
        # Every email goes out under our sending domain, and the two caps above
        # don't bound the total.
        self.NOTIFY_DAILY_CAP: int = int(os.getenv("NOTIFY_DAILY_CAP", "200"))
        # Resend refuses a malformed sender, and the mailer reads that as
        # undeliverable, so every pending email would close and drop its
        # address. A link without job= would send a broken one. Neither shows
        # up until someone's search finishes, so refuse to start instead.
        if self.NOTIFY_FROM and not _SENDER.match(self.NOTIFY_FROM):
            raise ValueError(
                f"NOTIFY_FROM={self.NOTIFY_FROM!r} is not an address or "
                "'Name <address>'."
            )
        for url in self.NOTIFY_RESULT_URLS:
            parts = urlsplit(url)
            if (
                parts.scheme not in ("http", "https")
                or not parts.netloc
                or not url.endswith(("?job=", "&job="))
            ):
                raise ValueError(
                    f"NOTIFY_RESULT_URLS entry {url!r} must be an http(s) URL "
                    "ending in ?job= or &job=."
                )

        # How a session opened from a Logan search narrows the match set from
        # chat. "off" (the default) is the shipped behaviour. "tool" gives the
        # model a query_logan_hits tool over the job's export, read through the
        # cache only. An unknown value refuses to start (see
        # parse_narrowing_mode).
        self.LOGAN_NARROWING_MODE: NarrowingMode = parse_narrowing_mode(
            os.getenv("LOGAN_NARROWING_MODE")
        )

        # Galaxy job execution. Empty API key disables the Galaxy endpoints --
        # the key is a service account, so jobs land in one shared account
        # rather than the visitor's own Galaxy session.
        self.GALAXY_API_URL: str = os.getenv(
            "GALAXY_API_URL", "https://test.galaxyproject.org/api"
        )
        # Galaxy's web root. bioblend wants this rather than the API URL, and
        # so do the login and ownership-record URLs -- derive it once here
        # instead of stripping "/api" at each call site, where a str.replace
        # would also eat an "/api" in the middle of a hostname or path.
        self.GALAXY_BASE_URL: str = self.GALAXY_API_URL.rstrip("/").removesuffix("/api")
        self.GALAXY_API_KEY: str = os.getenv("GALAXY_API_KEY", "")
        # Partner jobs only ever run on the service account, so without its key
        # every partner call would 503.
        if self.PARTNER_API_ENABLED and not self.GALAXY_API_KEY:
            raise ValueError("PARTNER_API_ENABLED needs GALAXY_API_KEY")

        # The Galaxy this deployment submitted to before GALAXY_API_URL was
        # re-pointed, kept so job ids handed out back then still resolve. Only
        # ever read from, on its own service key, and chosen by job id length
        # (see app/core/galaxy_target.py). Unset means no fallback.
        self.GALAXY_LEGACY_API_URL: str = os.getenv("GALAXY_LEGACY_API_URL", "")
        self.GALAXY_LEGACY_BASE_URL: str = self.GALAXY_LEGACY_API_URL.rstrip(
            "/"
        ).removesuffix("/api")
        self.GALAXY_LEGACY_API_KEY: str = os.getenv("GALAXY_LEGACY_API_KEY", "")
        # A user's bearer is no good there, so without the key every legacy
        # read would fail.
        if self.GALAXY_LEGACY_API_URL and not self.GALAXY_LEGACY_API_KEY:
            raise ValueError("GALAXY_LEGACY_API_URL needs GALAXY_LEGACY_API_KEY")

        # Galaxy tool IDs
        self.GALAXY_UPLOAD_TOOL_ID: str = os.getenv("GALAXY_UPLOAD_TOOL_ID", "upload1")
        self.GALAXY_RANDOM_LINES_TOOL_ID: str = os.getenv(
            "GALAXY_RANDOM_LINES_TOOL_ID", "random_lines1"
        )
        # Versioned rather than short id: kmindex_query's parameter shape has
        # changed across releases, so pinning keeps tool_inputs valid. 0.7.1 is
        # the first with the merge input; submit only sends it from 0.7.1 on,
        # so this can still be pointed back at 0.7.0.
        self.GALAXY_KMINDEX_TOOL_ID: str = os.getenv(
            "GALAXY_KMINDEX_TOOL_ID",
            "toolshed.g2.bx.psu.edu/repos/iuc/kmindex/kmindex_query/0.7.1+galaxy0",
        )
        # Let Galaxy answer a repeated query with its finished job. A switch so
        # it can be turned off without a deploy if the cache ever hands back
        # something it shouldn't.
        self.KMINDEX_USE_CACHED_JOBS: bool = os.getenv(
            "KMINDEX_USE_CACHED_JOBS", "true"
        ).lower() in ("1", "true", "yes")

        # Which Galaxy OIDC backend links accounts (the provider name in Galaxy's
        # oidc_backends_config.xml). Used to build the connect-your-account URL.
        self.GALAXY_OIDC_PROVIDER: str = os.getenv("GALAXY_OIDC_PROVIDER", "keycloak")

        # Keycloak / OIDC settings
        self.KEYCLOAK_ISSUER_URL: str = os.getenv(
            "KEYCLOAK_ISSUER_URL",
            "http://localhost:8180/realms/galaxy",
        )
        self.KEYCLOAK_CLIENT_ID: str = os.getenv("KEYCLOAK_CLIENT_ID", "brc-analytics")
        self.KEYCLOAK_CLIENT_SECRET: str = os.getenv(
            "KEYCLOAK_CLIENT_SECRET", "brc-analytics-dev-secret"
        )
        self.KEYCLOAK_REDIRECT_URI: str = os.getenv(
            "KEYCLOAK_REDIRECT_URI",
            "http://localhost:8000/api/v1/auth/callback",
        )

        # Frontend URL for post-auth redirect
        self.FRONTEND_URL: str = os.getenv("FRONTEND_URL", "http://localhost:3000")


@lru_cache()
def get_settings() -> Settings:
    """Get cached settings instance."""
    return Settings()
