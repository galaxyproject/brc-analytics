"""sentry-sdk 3 collects request bodies, query strings, and GenAI prompts and
replies by default, and its Pydantic AI integration is on whenever pydantic-ai
is installed. These drive real requests and agent runs with sentinels in them
and check none reach any envelope Sentry would send."""

import json
from typing import Annotated
from unittest.mock import AsyncMock, MagicMock

import httpx
import openai
import pytest
import sentry_sdk
from pydantic import BaseModel, Field
from pydantic_ai import Agent
from pydantic_ai.exceptions import AgentRunError, ModelHTTPError
from pydantic_ai.messages import ModelResponse, TextPart, ToolCallPart
from pydantic_ai.models.function import FunctionModel
from sentry_sdk.transport import Transport

from app.api.v1 import auth as auth_api
from app.core.dependencies import get_assistant_agent
from app.core.sentry import sentry_init_options
from app.services.assistant_agent import AssistantTimeoutError


@pytest.fixture(autouse=True)
def _offline_sentry(monkeypatch):
    """init() falls back to SENTRY_DSN, so a DSN in the environment would let
    the app's own init, or the reset after each test, open a live client."""
    monkeypatch.setenv("SENTRY_DSN", "")


def _capture():
    transport = _EnvelopeTransport()
    sentry_sdk.init(
        dsn="https://examplePublicKey@example.ingest.sentry.io/1",
        transport=transport,
        **sentry_init_options(),
    )
    return transport


def _dumped(transport) -> str:
    return json.dumps([payload for _, payload in transport.items], default=str)


class _EnvelopeTransport(Transport):
    def __init__(self, options=None):
        super().__init__(options)
        self.items = []

    def capture_envelope(self, envelope):
        for item in envelope.items:
            self.items.append((item.type, item.payload.json))


def test_assistant_chats_stay_out_of_traces():
    prompt, reply = "prompt-sentinel-91a", "reply-sentinel-47c"
    transport = _EnvelopeTransport()
    sentry_sdk.init(
        dsn="https://examplePublicKey@example.ingest.sentry.io/1",
        transport=transport,
        **sentry_init_options(),
    )
    try:
        agent = Agent(
            FunctionModel(lambda messages, info: ModelResponse(parts=[TextPart(reply)]))
        )
        with sentry_sdk.start_span(name="turn"):
            agent.run_sync(f"Find genomes for {prompt}")
        sentry_sdk.flush()
    finally:
        sentry_sdk.get_client().close()
        sentry_sdk.init()

    spans = [
        span["name"]
        for kind, payload in transport.items
        if kind == "span"
        for span in payload["items"]
    ]
    # The integration did trace the run, so the check below is not vacuous.
    assert any(name.startswith("invoke_agent") for name in spans), spans
    dumped = json.dumps([payload for _, payload in transport.items], default=str)
    assert prompt not in dumped
    assert reply not in dumped


def test_tool_calls_the_model_retries_are_not_reported():
    transport = _EnvelopeTransport()
    sentry_sdk.init(
        dsn="https://examplePublicKey@example.ingest.sentry.io/1",
        transport=transport,
        **sentry_init_options(),
    )
    calls = []

    def model(messages, info):
        calls.append(len(messages))
        if len(calls) == 1:
            return ModelResponse(
                parts=[ToolCallPart("query_catalog", {"limit": 20}, "call_1")]
            )
        if len(calls) == 2:
            return ModelResponse(
                parts=[ToolCallPart("query_catalog", {"limit": 5}, "call_2")]
            )
        return ModelResponse(parts=[TextPart("done")])

    agent = Agent(FunctionModel(model))

    @agent.tool_plain
    def query_catalog(limit: Annotated[int, Field(le=10)]) -> str:
        return f"{limit} rows"

    try:
        result = agent.run_sync("list some organisms")
        sentry_sdk.flush()
    finally:
        sentry_sdk.get_client().close()
        sentry_sdk.init()

    # The first call failed validation and the model was asked to retry.
    assert result.output == "done" and len(calls) == 3
    assert [kind for kind, _ in transport.items if kind == "event"] == []


def test_a_failed_chat_request_keeps_the_message_and_credentials_out(client):
    """The chat message is a user's text, often a sequence, and the request
    carries session cookies and tokens; a failed turn reports none of them."""
    secret = "chat-sentinel-c41"
    transport = _EnvelopeTransport()
    sentry_sdk.init(
        dsn="https://examplePublicKey@example.ingest.sentry.io/1",
        transport=transport,
        **sentry_init_options(),
    )
    agent = client.app.dependency_overrides[get_assistant_agent]()
    agent.chat_with_telemetry = AsyncMock(
        side_effect=AssistantTimeoutError("The assistant took too long")
    )
    try:
        client.cookies.set("csrftoken", secret)
        resp = client.post(
            "/api/v1/assistant/chat",
            json={"message": f"Find assemblies matching {secret}"},
            headers={"Authorization": f"Bearer {secret}", "X-Forwarded-For": secret},
        )
        sentry_sdk.flush()
    finally:
        sentry_sdk.get_client().close()
        sentry_sdk.init()

    assert resp.status_code == 504
    # The failure was reported, so the check below is not vacuous.
    assert any(kind == "event" for kind, _ in transport.items)
    dumped = json.dumps([payload for _, payload in transport.items], default=str)
    assert secret not in dumped


def _provider_rejects(secret):
    def model(messages, info):
        request = httpx.Request("POST", "https://models.example.org/v1/chat")
        body = {"error": {"message": f"flagged: {secret}"}}
        try:
            raise openai.BadRequestError(
                f"Error code: 400 - {body}",
                response=httpx.Response(400, request=request),
                body=body,
            )
        except openai.BadRequestError as e:
            raise ModelHTTPError(
                status_code=400, model_name="MiniMax-M2.7", body=body
            ) from e

    return Agent(FunctionModel(model))


def _output_rejected(secret):
    def model(messages, info):
        name = info.output_tools[0].name
        return ModelResponse(parts=[ToolCallPart(name, {"limit": secret}, "call_1")])

    class Query(BaseModel):
        limit: int

    return Agent(FunctionModel(model), output_type=Query, retries=0)


@pytest.mark.parametrize("make_agent", [_provider_rejects, _output_rejected])
def test_failed_runs_keep_model_text_out_of_errors(make_agent):
    """A failed run is reported even when the app handles it, and the error
    message is where a provider's echo of the request, or output the model
    produced, would otherwise ride along."""
    secret = "model-sentinel-6f2"
    transport = _capture()
    try:
        with pytest.raises(AgentRunError):
            make_agent(secret).run_sync("list some organisms")
        sentry_sdk.flush()
    finally:
        sentry_sdk.get_client().close()
        sentry_sdk.init()

    events = [payload for kind, payload in transport.items if kind == "event"]
    assert events
    assert secret not in _dumped(transport)


def test_provider_errors_keep_their_status_and_model():
    secret = "model-sentinel-6f2"
    transport = _capture()
    try:
        with pytest.raises(ModelHTTPError):
            _provider_rejects(secret).run_sync("list some organisms")
        sentry_sdk.flush()
    finally:
        sentry_sdk.get_client().close()
        sentry_sdk.init()

    values = [
        v["value"]
        for kind, payload in transport.items
        if kind == "event"
        for v in payload["exception"]["values"]
    ]
    assert "status_code: 400, model_name: MiniMax-M2.7, body: [Filtered]" in values
    assert "Error code: 400, body: [Filtered]" in values


def test_auth_callback_code_and_state_stay_out(client):
    """The OIDC code and state ride in the callback's query string."""
    secret = "oidc-sentinel-0b8"
    auth = MagicMock()
    auth.exchange_code = AsyncMock(side_effect=RuntimeError("Keycloak said no"))

    async def no_db():
        yield None

    # Keyed on what the route module holds: conftest swaps get_auth_service
    # out, so which object the route captured depends on import order.
    client.app.dependency_overrides[auth_api.get_auth_service] = lambda: auth
    client.app.dependency_overrides[auth_api.get_db_session] = no_db
    transport = _capture()
    try:
        resp = client.get(f"/api/v1/auth/callback?code={secret}&state={secret}")
        sentry_sdk.flush()
    finally:
        sentry_sdk.get_client().close()
        sentry_sdk.init()

    assert resp.status_code == 500, resp.text
    # The failed exchange was reported and the request traced, so the check
    # below is not vacuous.
    kinds = {kind for kind, _ in transport.items}
    assert {"event", "span"} <= kinds, kinds
    assert secret not in _dumped(transport)
