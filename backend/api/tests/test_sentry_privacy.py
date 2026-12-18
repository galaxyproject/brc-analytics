"""sentry-sdk 3 collects request bodies, query strings, and GenAI prompts and
replies by default, and its Pydantic AI integration is on whenever pydantic-ai
is installed. These drive real requests and agent runs with sentinels in them
and check none reach any envelope Sentry would send."""

import asyncio
from typing import Annotated
from unittest.mock import AsyncMock, MagicMock

import httpx
import openai
import pytest
import redis
import sentry_sdk
from pydantic import BaseModel, Field
from pydantic_ai import Agent
from pydantic_ai.exceptions import AgentRunError, ModelHTTPError
from pydantic_ai.messages import ModelResponse, TextPart, ToolCallPart
from pydantic_ai.models.function import FunctionModel

from app.api.v1 import auth as auth_api
from app.core.dependencies import get_assistant_agent
from app.core.session_signing import browser_cookie_name
from app.services.assistant_agent import AssistantTimeoutError
from app.services.auth_service import AuthService


def test_assistant_chats_stay_out_of_traces(sentry_capture):
    prompt, reply = "prompt-sentinel-91a", "reply-sentinel-47c"
    agent = Agent(
        FunctionModel(lambda messages, info: ModelResponse(parts=[TextPart(reply)]))
    )
    with sentry_sdk.start_span(name="turn"):
        agent.run_sync(f"Find genomes for {prompt}")
    sentry_sdk.flush()

    # The integration did trace the run, so the check below is not vacuous.
    names = [span["name"] for span in sentry_capture.spans]
    assert any(name.startswith("invoke_agent") for name in names), names
    assert prompt not in sentry_capture.dumped()
    assert reply not in sentry_capture.dumped()


def test_tool_calls_the_model_retries_are_not_reported(sentry_capture):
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

    result = agent.run_sync("list some organisms")
    sentry_sdk.flush()

    # The first call failed validation and the model was asked to retry.
    assert result.output == "done" and len(calls) == 3
    assert sentry_capture.events == []


def test_a_failed_chat_request_keeps_the_message_and_credentials_out(
    client, sentry_capture
):
    """The chat message is a user's text, often a sequence, and the request
    carries session cookies and tokens; a failed turn reports none of them."""
    secret = "chat-sentinel-c41"
    agent = client.app.dependency_overrides[get_assistant_agent]()
    agent.chat_with_telemetry = AsyncMock(
        side_effect=AssistantTimeoutError("The assistant took too long")
    )
    client.cookies.set(browser_cookie_name(), secret)
    resp = client.post(
        "/api/v1/assistant/chat",
        json={"message": f"Find assemblies matching {secret}"},
        headers={"Authorization": f"Bearer {secret}", "X-Forwarded-For": secret},
    )
    sentry_sdk.flush()

    assert resp.status_code == 504
    # The failure was reported, so the check below is not vacuous.
    assert sentry_capture.events
    assert secret not in sentry_capture.dumped()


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
def test_failed_runs_keep_model_text_out_of_errors(make_agent, sentry_capture):
    """A failed run is reported even when the app handles it, and the error
    message is where a provider's echo of the request, or output the model
    produced, would otherwise ride along."""
    secret = "model-sentinel-6f2"
    with pytest.raises(AgentRunError):
        make_agent(secret).run_sync("list some organisms")
    sentry_sdk.flush()

    assert sentry_capture.events
    assert secret not in sentry_capture.dumped()


def test_provider_errors_keep_their_status_and_model(sentry_capture):
    with pytest.raises(ModelHTTPError):
        _provider_rejects("model-sentinel-6f2").run_sync("list some organisms")
    sentry_sdk.flush()

    values = [
        v["value"] for e in sentry_capture.events for v in e["exception"]["values"]
    ]
    assert "status_code: 400, model_name: MiniMax-M2.7, body: [Filtered]" in values
    assert "Error code: 400, body: [Filtered]" in values


def test_auth_callback_code_and_state_stay_out(client, sentry_capture):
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
    resp = client.get(f"/api/v1/auth/callback?code={secret}&state={secret}")
    sentry_sdk.flush()

    assert resp.status_code == 500, resp.text
    # The failed exchange was reported and the request traced, so the check
    # below is not vacuous.
    assert {"event", "span"} <= sentry_capture.kinds, sentry_capture.kinds
    assert secret not in sentry_capture.dumped()


def test_login_tokens_stay_out_of_redis_spans(sentry_capture):
    """The session store writes the OIDC tokens with SETEX, and Sentry's Redis
    spans carry command values unless database_query_data is off. No server is
    needed: the span is recorded even though the connection is refused."""
    secret = "token-sentinel-4d7"
    auth = AuthService("redis://127.0.0.1:1/0")

    async def go():
        with sentry_sdk.start_span(name="callback"):
            with pytest.raises(redis.RedisError):
                await auth.create_session({"access_token": secret})

    asyncio.run(go())
    sentry_sdk.flush()

    names = [span["name"] for span in sentry_capture.spans]
    assert any(name.startswith("SETEX") for name in names), names
    assert secret not in sentry_capture.dumped()
