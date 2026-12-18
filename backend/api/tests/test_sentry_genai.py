"""sentry-sdk 3 records GenAI prompts and replies by default, and its Pydantic AI
integration is on whenever pydantic-ai is installed, so without the app's
data_collection settings every assistant chat would be copied into Sentry."""

import json
from typing import Annotated
from unittest.mock import AsyncMock

import sentry_sdk
from pydantic import Field
from pydantic_ai import Agent
from pydantic_ai.messages import ModelResponse, TextPart, ToolCallPart
from pydantic_ai.models.function import FunctionModel
from sentry_sdk.transport import Transport

from app.core.dependencies import get_assistant_agent
from app.core.sentry import sentry_init_options
from app.services.assistant_agent import AssistantTimeoutError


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
