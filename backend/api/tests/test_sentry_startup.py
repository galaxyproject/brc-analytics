"""Regression tests for Sentry startup wiring."""

import base64
import json
import logging

import pytest
import sentry_sdk

from app.core.sentry import before_send, before_send_span
from app.main import create_app


@pytest.fixture()
def sentry_events(sentry_app_capture):
    return sentry_app_capture.events


def test_create_app_with_sentry_dsn(sentry_events):
    app = create_app()

    assert app.title == "BRC Analytics API"
    # Without the filter, caller-input MCP errors flood Sentry as errors.
    assert sentry_sdk.get_client().options["before_send"] is before_send
    # The MCP integration records tool arguments, a query sequence among them.
    assert sentry_sdk.get_client().options["before_send_span"] is before_send_span
    # Logged errors are most of what this app reports; sentry-sdk 3 makes them
    # breadcrumbs only unless the logging integration is set up for events.
    logging.getLogger("app.services.galaxy_service").error("Galaxy is down")
    sentry_sdk.flush()
    assert any(
        (e.get("logentry") or {}).get("message") == "Galaxy is down"
        for e in sentry_events
    )


def test_sentry_events_carry_no_query_sequence(sentry_events):
    """A partner submit error once put a user's whole query into Sentry via
    the frame's local variables (BRC-ANALYTICS-DEV-7J)."""
    create_app()
    sequence = "ACGTTGCA" * 40
    try:
        raise RuntimeError("submit failed")
    except RuntimeError:
        logging.getLogger("app.services.kmindex_submissions").exception(
            "Failed to record kmindex submission %s", "job1"
        )
    sentry_sdk.flush()

    assert sentry_events
    assert sequence not in json.dumps(sentry_events)


def test_sentry_does_not_attach_request_bodies(sentry_events):
    # The partner submit body is the query itself.
    create_app()

    options = sentry_sdk.get_client().options
    assert options["max_request_body_size"] == "never"
    assert options["data_collection"]["http_bodies"] == []


def test_sentry_collects_no_locals_user_info_or_chat_content(sentry_events):
    # sentry-sdk 3 collects all of these by default; 2.x did not without
    # send_default_pii. Locals and chats can hold a user's query sequence.
    create_app()

    collection = sentry_sdk.get_client().options["data_collection"]
    assert collection["stack_frame_variables"] is False
    assert collection["user_info"] is False
    assert collection["cookies"]["mode"] == "off"
    assert collection["gen_ai"] == {"inputs": False, "outputs": False}
    assert collection["mcp"]["outputs"] is False


def test_sentry_events_carry_no_query_url(sentry_events):
    """Galaxy's error bodies echo the submitted base64:// query URL, and
    bioblend's str(e) carries the body into logs and exception values."""
    create_app()
    sentry_events.clear()  # startup's own catalog errors
    encoded = base64.b64encode(b">q\n" + b"ACGTTGCA" * 40).decode("ascii")
    body = f'{{"err_msg": "bad request", "url": "base64://{encoded}"}}'
    log = logging.getLogger("app.services.galaxy_service")
    log.warning("Galaxy said: %s", body)  # becomes a breadcrumb
    log.error(f"Failed to submit kmindex query: {body}")
    log.error("Failed to submit kmindex query: %s", body)
    try:
        raise RuntimeError(f"kmindex query submission failed: {body}")
    except RuntimeError:
        log.exception("submit failed")
    sentry_sdk.capture_message(f"submit failed: {body}")
    sentry_sdk.flush()

    assert len(sentry_events) == 4
    dumped = json.dumps(sentry_events)
    assert encoded not in dumped
    assert "base64://[Filtered]" in dumped


def test_log_records_stay_out_of_sentry_logs(sentry_app_capture):
    """Sentry Logs skip before_send, so the base64:// query scrub never runs on
    a log record; level=None keeps records out of Sentry entirely. Errors
    still arrive as events, scrubbed."""
    create_app()
    encoded = base64.b64encode(b">q\n" + b"ACGTTGCA" * 40).decode("ascii")
    body = f'{{"err_msg": "bad request", "url": "base64://{encoded}"}}'
    log = logging.getLogger("app.services.galaxy_service")
    for level in (logging.INFO, logging.WARNING, logging.ERROR):
        log.log(level, "Galaxy said: %s", body)
    sentry_sdk.flush()

    assert "event" in sentry_app_capture.kinds
    assert "log" not in sentry_app_capture.kinds
    assert encoded not in sentry_app_capture.dumped()
