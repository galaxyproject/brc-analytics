import logging
import os
import re
from pathlib import Path
from types import TracebackType
from typing import Any, Optional

from fastmcp.exceptions import FastMCPError, McpError
from pydantic import ValidationError
from sentry_sdk.integrations.logging import LoggingIntegration
from sentry_sdk.integrations.pydantic_ai import PydanticAIIntegration

from app.core.errors import CallerInputError, GalaxyDownHTTPException

_APP_DIR = str(Path(__file__).resolve().parent.parent) + os.sep

# A kmindex query goes to Galaxy as a base64:// URL holding the user's
# sequences. Galaxy echoes the request in its error bodies, and bioblend puts
# the body in str(e), so a failed submit can carry the query into an event.
_QUERY_URL = re.compile(r"base64://\S+")
_QUERY_PLACEHOLDER = "base64://[Filtered]"


def _unwrap(exc: BaseException) -> BaseException:
    # fastmcp reports tool/resource failures as `raise ToolError(...) from e`,
    # and since fastmcp 4 a resource failure is wrapped once more in the MCP
    # SDK's MCPError. Look through those wrappers only: any other exception in
    # the chain is a failure of its own (e.g. one raised while handling a
    # caller error) and has to be reported.
    while isinstance(exc, (FastMCPError, McpError)) and exc.__cause__ is not None:
        exc = exc.__cause__
    return exc


def _touches_app_code(tb: Optional[TracebackType]) -> bool:
    while tb is not None:
        if tb.tb_frame.f_code.co_filename.startswith(_APP_DIR):
            return True
        tb = tb.tb_next
    return False


def _is_mcp_argument_error(exc: BaseException, event: dict) -> bool:
    # fastmcp re-raises every pydantic ValidationError from a tool, including
    # ones from our own code in the tool body. Argument validation fails
    # before the tool function runs, so its traceback never reaches app code;
    # a body error always does, even one titled "call[...]" by a
    # TypeAdapter over a helper.
    if not isinstance(exc, ValidationError) or not exc.title.startswith("call["):
        return False
    if _touches_app_code(exc.__traceback__):
        return False
    trace = (event.get("contexts") or {}).get("trace") or {}
    return trace.get("op") == "mcp.server"


# bioblend logs a failed request's final error with the URL and object
# addresses baked into the message, so every job id opened a fresh issue and
# one Galaxy outage became dozens. Group on the message with those removed.
_VOLATILE = re.compile(r"\b(?:[0-9a-f]{16}){1,2}\b|0x[0-9a-f]+")


def _fingerprint_bioblend(event: dict) -> None:
    if event.get("logger") != "bioblend":
        return
    message = (event.get("logentry") or {}).get("message") or ""
    event["fingerprint"] = ["bioblend", _VOLATILE.sub("<id>", message)[:200]]


def _scrub(value: Any) -> Any:
    if isinstance(value, str):
        return _QUERY_URL.sub(_QUERY_PLACEHOLDER, value)
    return value


def _scrub_query_urls(event: dict) -> None:
    if "message" in event:
        event["message"] = _scrub(event["message"])
    logentry = event.get("logentry")
    if isinstance(logentry, dict):
        for key in ("message", "formatted"):
            if key in logentry:
                logentry[key] = _scrub(logentry[key])
        params = logentry.get("params")
        if isinstance(params, (list, tuple)):
            logentry["params"] = [_scrub(p) for p in params]
        elif isinstance(params, dict):
            logentry["params"] = {k: _scrub(v) for k, v in params.items()}
    for section, field in (("exception", "value"), ("breadcrumbs", "message")):
        container = event.get(section)
        if not isinstance(container, dict):
            continue
        for item in container.get("values") or []:
            if isinstance(item, dict) and field in item:
                item[field] = _scrub(item[field])


# Sentry's MCP integration records every tool argument on its span, with or
# without send_default_pii, so logan_submit's sequence would ride along on
# every traced call. before_send_span filters it from spans. sentry-sdk 3
# leaves span data out of an error's trace context, but scrub that too in
# case it comes back.
_MCP_SEQUENCE_ARGUMENT = "mcp.request.argument.sequence"


def _scrub_span_data(data: Any) -> None:
    if isinstance(data, dict) and _MCP_SEQUENCE_ARGUMENT in data:
        data[_MCP_SEQUENCE_ARGUMENT] = "[Filtered]"


def _scrub_mcp_arguments(event: dict) -> None:
    trace = (event.get("contexts") or {}).get("trace")
    if isinstance(trace, dict):
        _scrub_span_data(trace.get("data"))


def before_send_span(span: dict, hint: dict) -> dict:
    _scrub_span_data(span.get("attributes"))
    return span


# Model providers echo what they were sent or what the model replied in their
# errors, and pydantic-ai puts that body in its exception messages: a provider
# error carries the request back, a bad response its text, and a failed output
# validation the rejected output as input_value. Any of it can be a user's chat.
_MODEL_ERROR_MODULES = ("pydantic_ai", "openai", "anthropic")
_MODEL_ERROR_BODY = re.compile(r", body:.*|(?<=^Error code: \d{3}) - .*", re.DOTALL)
_VALIDATION_INPUT = re.compile(r"input_value=.*?, input_type=", re.DOTALL)


def _scrub_model_errors(event: dict) -> None:
    values = (event.get("exception") or {}).get("values") or []
    if not any(
        str(v.get("module") or "").startswith(_MODEL_ERROR_MODULES) for v in values
    ):
        return
    for v in values:
        value = v.get("value")
        if not isinstance(value, str):
            continue
        if str(v.get("module") or "").startswith(_MODEL_ERROR_MODULES):
            value = _MODEL_ERROR_BODY.sub(", body: [Filtered]", value)
        v["value"] = _VALIDATION_INPUT.sub("input_value=[Filtered], input_type=", value)


def before_send(event: dict, hint: dict) -> Optional[dict]:
    _scrub_mcp_arguments(event)
    _scrub_model_errors(event)
    # Scrub first so the bioblend fingerprint is built from the cleaned message.
    _scrub_query_urls(event)
    _fingerprint_bioblend(event)
    exc_info: Any = hint.get("exc_info")
    if exc_info and exc_info[1] is not None:
        exc = _unwrap(exc_info[1])
        if isinstance(
            exc, (CallerInputError, GalaxyDownHTTPException)
        ) or _is_mcp_argument_error(exc, event):
            return None
    return event


# Sentry's own list for matching what send_default_pii=False used to drop.
_CLIENT_ADDRESS_TERMS = ["forwarded", "-ip", "remote-", "via", "-user"]


def sentry_init_options() -> dict[str, Any]:
    """Everything sentry_sdk.init() gets apart from dsn, environment and release,
    so the app and the tests run Sentry the same way."""
    return {
        "traces_sample_rate": 1.0,
        "before_send": before_send,
        "before_send_span": before_send_span,
        # sentry-sdk 3 no longer turns the logging integration on, and with it
        # on, a logged error is only a breadcrumb unless event_level says so.
        # Most of what this app reports is logger.error/exception. level=None
        # keeps log records out of Sentry Logs; they carry Galaxy error bodies
        # and query URLs.
        # sentry-sdk 3 also reports every tool call the model gets wrong and is
        # asked to retry, arguments included. Those are routine, and the model
        # recovers from them; a run that fails outright is still reported.
        "integrations": [
            LoggingIntegration(event_level=logging.ERROR, level=None),
            PydanticAIIntegration(handled_tool_call_exceptions=False),
        ],
        # Search queries are users' sequences, some unpublished, and they sit
        # in frame locals and request bodies; keep both out of events.
        "max_request_body_size": "never",
        # sentry-sdk 3's defaults collect more than 2.x did without
        # send_default_pii: bodies, user info, GenAI prompts and responses
        # (the assistant's chats), MCP results. Turn each back off. MCP tool
        # arguments stay on for debugging; before_send_span drops the sequence.
        "data_collection": {
            "user_info": False,
            "cookies": {"mode": "off"},
            "http_bodies": [],
            "stack_frame_variables": False,
            "gen_ai": {"inputs": False, "outputs": False},
            "mcp": {"inputs": True, "outputs": False},
            "database_query_data": False,
            "queues": False,
            # The built-in denylist already drops auth, token, key, cookie and
            # session values; these add the client-address headers nginx sets.
            "http_headers": {
                "request": {"mode": "denylist", "terms": _CLIENT_ADDRESS_TERMS}
            },
            # The auth callback's code and state, and search URLs carrying a
            # user's sequence; the route already names what was called.
            "url_query_params": {"mode": "off"},
        },
    }
