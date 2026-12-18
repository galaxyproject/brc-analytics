"""Shared fixtures for the assistant API tests.

The stubbed-app fixtures live here rather than in a test module so more than
one test file can build on them without importing fixtures across modules.
"""

from __future__ import annotations

import copy
import json
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock

import duckdb
import pytest
import sentry_sdk
from fastapi.testclient import TestClient
from sentry_sdk.transport import Transport

from app.core.config import get_settings
from app.core.dependencies import reset_all_services
from app.core.sentry import sentry_init_options
from app.core.session_signing import browser_cookie_name, sign_browser_id
from app.models.assistant import (
    AnalysisSchema,
    ChatResponse,
    SessionState,
    TurnTelemetry,
)
from tests.genes_helpers import GENE_SNAPSHOT_EXPORT
from tests.test_catalog_data import SAMPLE_ORGANISMS, SAMPLE_WORKFLOWS

SECRET = "test-secret-aaaaaaaaaaaaaaaaaaaa"
# The browser id cookie a bound test client presents.
TEST_BROWSER = "test-browser-id"


@pytest.fixture(scope="session")
def gene_snapshot_path(tmp_path_factory) -> Path:
    """The test gene snapshot, imported from GENE_SNAPSHOT_EXPORT."""
    path = tmp_path_factory.mktemp("genes") / "genes.duckdb"
    con = duckdb.connect(str(path))
    con.execute(f"IMPORT DATABASE '{GENE_SNAPSHOT_EXPORT}'")
    con.close()
    return path


@pytest.fixture(scope="module")
def gene_service(gene_snapshot_path):
    """A gene catalog service over the test gene snapshot."""
    from app.services.gene_catalog import GeneCatalogService

    service = GeneCatalogService.local(
        str(gene_snapshot_path), "https://brc-analytics.org/"
    )
    yield service
    service.close()


@pytest.fixture
def four_assembly(tmp_path, gene_snapshot_path):
    """A gene service over the test snapshot with FOUR_ASSEMBLIES_SQL applied."""
    from tests.genes_helpers import FOUR_ASSEMBLIES_SQL, altered_snapshot

    service = altered_snapshot(tmp_path, gene_snapshot_path, FOUR_ASSEMBLIES_SQL)
    yield service
    service.close()


@pytest.fixture
def four_assembly_client(four_assembly):
    """A client for the gene routes over four_assembly."""
    from tests.genes_helpers import make_client

    return make_client(four_assembly)


@pytest.fixture
def gene_client(gene_service):
    """A client for the gene routes, serving gene_service."""
    from tests.genes_helpers import make_client

    return make_client(gene_service)


@pytest.fixture(autouse=True)
def _local_gene_snapshot(gene_snapshot_path, monkeypatch):
    """Serve the test snapshot, so no test downloads the pinned one."""
    monkeypatch.setenv("GENE_SNAPSHOT_PATH", str(gene_snapshot_path))


@pytest.fixture(autouse=True)
def _fresh_settings():
    """Settings are lru_cached, so monkeypatched env leaks between tests."""
    get_settings.cache_clear()
    yield
    get_settings.cache_clear()


@pytest.fixture()
def app_with_stubbed_agent(tmp_path, monkeypatch):
    (tmp_path / "organisms.json").write_text(json.dumps(SAMPLE_ORGANISMS))
    (tmp_path / "workflows.json").write_text(json.dumps(SAMPLE_WORKFLOWS))
    monkeypatch.setenv("CATALOG_PATH", str(tmp_path))
    monkeypatch.setenv("SESSION_COOKIE_SECRET", SECRET)
    monkeypatch.setenv("AI_API_KEY", "stub")

    fake_cache = MagicMock()
    fake_cache.clear_caches = AsyncMock(return_value=0)
    fake_cache.close = AsyncMock()
    fake_auth = MagicMock()
    fake_auth.close = AsyncMock()

    from app.core import dependencies
    from app.core.config import get_settings

    get_settings.cache_clear()
    dependencies.reset_all_services()

    monkeypatch.setattr(
        dependencies, "get_cache_service", MagicMock(return_value=fake_cache)
    )
    monkeypatch.setattr(
        dependencies, "get_auth_service", MagicMock(return_value=fake_auth)
    )

    fake_agent = MagicMock()
    fake_agent.is_available.return_value = True
    fake_agent.settings = get_settings()
    fake_agent.get_provider.return_value = "anthropic"
    stub_turn = (
        ChatResponse(
            session_id="sess-abc",
            reply="hi",
            schema_state=AnalysisSchema(),
        ),
        TurnTelemetry(
            session_id="sess-abc",
            user_message="hello",
            assistant_reply="hi",
        ),
        # The state the turn left behind, which the agent hands back rather
        # than making the endpoint re-read it.
        SessionState(session_id="sess-abc"),
    )

    # Recording lives in the agent now, so the stub has to honour the sink.
    async def _chat_with_telemetry(*args, on_turn=None, on_session=None, **kwargs):
        if on_session is not None:
            await on_session(stub_turn[2].session_id)
        if on_turn is not None:
            await on_turn(stub_turn[1])
        return stub_turn

    fake_agent.chat_with_telemetry = AsyncMock(side_effect=_chat_with_telemetry)
    fake_agent.session_service = MagicMock()
    fake_agent.session_service.get_session = AsyncMock(
        return_value=SessionState(session_id="sess-abc")
    )
    fake_agent.session_service.save_session = AsyncMock()
    # sess-abc is bound to TEST_BROWSER: a client that calls bind_browser()
    # holds it.
    bindings = FakeBrowserBindings()
    bindings.bindings.add(("sess-abc", sign_browser_id(TEST_BROWSER)))
    fake_agent.session_service.bindings = bindings.bindings
    fake_agent.session_service.bind_browser = bindings.bind_browser
    fake_agent.session_service.is_browser_bound = bindings.is_browser_bound
    fake_agent.session_service.unbind_browser = bindings.unbind_browser
    fake_agent.session_service.delete_session = AsyncMock(return_value=True)
    fake_agent.compute_handoff = MagicMock(return_value=(False, None))
    # restore_session reconciles persisted state before handoff and re-derives
    # suggestions from it; stub both so the endpoint returns the real schema and a
    # concrete suggestions list, not MagicMocks.
    fake_agent.reconcile_schema = MagicMock(side_effect=lambda schema: schema)
    fake_agent._derive_suggestions = MagicMock(return_value=[])

    from app.main import create_app

    app = create_app()

    # FastAPI binds Depends() to the original function reference at import
    # time, so we override via app.dependency_overrides rather than monkeypatching.
    from app.core.dependencies import (
        check_rate_limit,
        get_assistant_agent,
        get_session_service,
    )

    async def _no_rate_limit():
        return {"limit": 100, "remaining": 100, "reset": 60}

    app.dependency_overrides[get_assistant_agent] = lambda: fake_agent
    app.dependency_overrides[get_session_service] = lambda: fake_agent.session_service
    app.dependency_overrides[check_rate_limit] = _no_rate_limit

    yield app


@pytest.fixture()
def client(app_with_stubbed_agent):
    return TestClient(app_with_stubbed_agent)


class FakeBrowserBindings:
    """In-memory stand-in for the session service's browser bindings."""

    def __init__(self):
        self.bindings: set[tuple[str, str]] = set()

    async def bind_browser(self, session_id: str, binding: str) -> None:
        self.bindings.add((session_id, binding))

    async def is_browser_bound(self, session_id: str, binding: str) -> bool:
        return (session_id, binding) in self.bindings

    async def unbind_browser(self, binding: str) -> bool:
        held = {pair for pair in self.bindings if pair[1] == binding}
        self.bindings -= held
        return bool(held)


def bind_browser(client: TestClient, session_service=None, session_id=None) -> None:
    """Bind session_id, if given, to the test client's browser.

    A client that already has a browser id from a response keeps it; one
    without is given TEST_BROWSER.
    """
    name = browser_cookie_name()
    browser_id = client.cookies.get(name)
    if browser_id is None:
        browser_id = TEST_BROWSER
        client.cookies.set(name, browser_id)
    if session_id is not None:
        session_service.bindings.add((session_id, sign_browser_id(browser_id)))


# ---------- Catalog fixtures shared by the MCP and assistant CatalogData tests ----------


@pytest.fixture()
def catalog_dir(tmp_path):
    """Write SAMPLE_ORGANISMS plus the given workflows; return the directory."""

    def _write(workflows):
        (tmp_path / "organisms.json").write_text(json.dumps(SAMPLE_ORGANISMS))
        (tmp_path / "workflows.json").write_text(json.dumps(workflows))
        return str(tmp_path)

    return _write


@pytest.fixture()
def shared_workflows():
    """varcall-haploid listed under Transcriptomics as well as Variant Calling,
    like generic-non-segmented-viral-variant-calling in the real catalog."""
    workflows = copy.deepcopy(SAMPLE_WORKFLOWS)
    workflows[0]["workflows"].append(copy.deepcopy(workflows[1]["workflows"][0]))
    return workflows


@pytest.fixture()
def scope_split_workflows(shared_workflows):
    """Like shared_workflows, but the first (Transcriptomics) copy is
    ORGANISM-scope, so only the later Variant Calling copy is servable."""
    shared_workflows[0]["workflows"][-1]["scope"] = "ORGANISM"
    return shared_workflows


# -- Sentry --------------------------------------------------------------------

_TEST_DSN = "https://examplePublicKey@example.ingest.sentry.io/1"


class SentryRecorder(Transport):
    """Keeps every envelope item, whatever its type, so data reaching Sentry
    through a new item type still shows up."""

    def __init__(self, options=None):
        super().__init__(options)
        self.items: list[tuple[str, object]] = []
        self.events: list[dict] = []

    def capture_envelope(self, envelope):
        for item in envelope.items:
            self.items.append((item.type, item.payload.json))
            if item.type == "event":
                self.events.append(item.payload.json)

    @property
    def kinds(self) -> set[str]:
        return {kind for kind, _ in self.items}

    @property
    def spans(self) -> list[dict]:
        return [
            span
            for kind, payload in self.items
            if kind == "span"
            for span in payload["items"]
        ]

    def dumped(self) -> str:
        return json.dumps([payload for _, payload in self.items], default=str)


@pytest.fixture(autouse=True)
def _offline_sentry(monkeypatch):
    """init() falls back to SENTRY_DSN, so a DSN in the environment would let
    create_app(), or the reset after a Sentry test, open a live client."""
    monkeypatch.setenv("SENTRY_DSN", "")


@pytest.fixture()
def sentry_capture():
    """Sentry set up as the app sets it up, delivering to memory. Flush before
    reading the recorder."""
    recorder = SentryRecorder()
    sentry_sdk.init(dsn=_TEST_DSN, transport=recorder, **sentry_init_options())
    yield recorder
    sentry_sdk.get_client().close()
    sentry_sdk.init()


@pytest.fixture()
def sentry_app_capture(monkeypatch):
    """A DSN for create_app() to find, with its client delivering to memory."""
    recorder = SentryRecorder()
    real_init = sentry_sdk.init
    monkeypatch.setattr(
        sentry_sdk,
        "init",
        lambda *args, **kwargs: real_init(*args, transport=recorder, **kwargs),
    )
    monkeypatch.setenv("SENTRY_DSN", _TEST_DSN)
    get_settings.cache_clear()
    reset_all_services()
    yield recorder
    sentry_sdk.get_client().close()
    monkeypatch.setenv("SENTRY_DSN", "")
    get_settings.cache_clear()
    real_init()
