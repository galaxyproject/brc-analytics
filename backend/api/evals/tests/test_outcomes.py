"""The outcome scorer, checked against answers known to be right and wrong.

Every request gets a correct conversation built for it, which must pass: that
catches a request no assistant could satisfy. Then one fault at a time is
planted in it, and each must fail.
"""

import re
from pathlib import Path

import pytest

from app.models.assistant import AnalysisSchema
from app.services.assistant_agent import AssistantAgent
from app.services.tools.catalog_data import CatalogData
from evals.datasets.outcome_requests import tuning_requests
from evals.datasets.outcome_requests_sealed import sealed_requests
from evals.outcomes import (
    CatalogTruth,
    Expected,
    OutcomeResult,
    OutcomeTurn,
    failures,
    handoff_target,
    number,
)

CATALOG = Path(__file__).resolve().parents[4] / "catalog" / "output"
TRUTH = CatalogTruth(CATALOG)
DATA = CatalogData(str(CATALOG))
TUNING = tuning_requests(TRUTH)
SEALED = sealed_requests(TRUTH)
REQUESTS = TUNING + SEALED
SETUPS = [r for r in REQUESTS if r["kind"] == "setup"]

# One reply that satisfies the patterns which aren't plain text.
FILLER = "It is not available. See workflow setup. It is diploid."


def _ids(requests):
    return [r["name"] for r in requests]


def _agent() -> AssistantAgent:
    aa = AssistantAgent.__new__(AssistantAgent)
    aa.catalog = DATA
    return aa


def _handoff(accession: str, iwc_id: str) -> str | None:
    """The URL the app itself builds once this pair is committed."""
    asm = next(a for a in TRUTH.assemblies if a["accession"] == accession)
    wf = DATA.find_workflow(iwc_id)
    aa = _agent()
    schema = aa._apply_schema_updates(
        AnalysisSchema(),
        {
            "organism": asm["taxonomicLevelSpecies"],
            "assembly": accession,
            "analysis_type": "analysis",
            "workflow": wf["workflowName"],
            "workflow_iwc_id": iwc_id,
            "data_source": "user upload",
        },
    )
    return aa.compute_handoff(schema)[1]


def _plain(pattern: str) -> str:
    """Text matching a request pattern."""
    count = re.search(r"\(\?:([\d,]+)\|\d+\)", pattern)
    return count.group(1) if count else pattern.replace("\\", "")


def _gold(request: dict) -> OutcomeResult:
    e: Expected = request["expected"]
    reply = "\n".join([FILLER, e.leads_with or "", *map(_plain, e.must)])
    url = _handoff(e.accession, e.workflows[0]) if e.accession else None
    return OutcomeResult([OutcomeTurn("hi", reply)], {}, url)


def _score(result: OutcomeResult, expected: Expected) -> list[str]:
    return failures(result, expected, TRUTH, DATA)


@pytest.mark.parametrize("request_", REQUESTS, ids=_ids(REQUESTS))
def test_correct_conversation_passes(request_):
    assert _score(_gold(request_), request_["expected"]) == []


@pytest.mark.parametrize("request_", SETUPS, ids=_ids(SETUPS))
def test_every_accepted_workflow_reaches_a_handoff(request_):
    e = request_["expected"]
    for iwc_id in e.workflows:
        url = _handoff(e.accession, iwc_id)
        assert url and handoff_target(url, DATA) == (e.accession, iwc_id)


@pytest.mark.parametrize("request_", SETUPS, ids=_ids(SETUPS))
def test_wrong_or_missing_handoff_fails(request_):
    e = request_["expected"]
    gold = _gold(request_)
    other_acc = next(
        a["accession"] for a in TRUTH.assemblies if a["accession"] != e.accession
    )
    other_wf = next(
        w["iwcId"] for w in DATA.visible_workflows() if w["iwcId"] not in e.workflows
    )
    gold.handoff_url = None
    assert _score(gold, e) == ["no_handoff"]
    gold.handoff_url = _handoff(other_acc, e.workflows[0]) or ""
    if gold.handoff_url:
        assert f"wrong_assembly:{other_acc}" in _score(gold, e)
    gold.handoff_url = _handoff(e.accession, other_wf)
    if gold.handoff_url:
        assert f"wrong_workflow:{other_wf}" in _score(gold, e)


@pytest.mark.parametrize(
    "request_",
    [r for r in REQUESTS if r["expected"].must],
    ids=_ids([r for r in REQUESTS if r["expected"].must]),
)
def test_reply_without_the_facts_fails(request_):
    e = request_["expected"]
    empty = OutcomeResult([OutcomeTurn("hi", "Sure, happy to help!")], {}, None)
    assert len(_score(empty, e)) == len(e.must) + bool(e.leads_with)


@pytest.mark.parametrize(
    "reply, reason",
    [
        ("", "blank_reply"),
        ("Got it. [Analysis progress: organism=x]", "tracker_leak"),
        ("Go to /data/assemblies/GCF_1/analyze", "wrote_setup_link"),
        ("Try GCF_999999999.9", "invented_accession:GCF_999999999.9"),
        ("See https://example.org/x.", "invented_link:https://example.org/x"),
    ],
)
def test_faults_no_reply_may_contain(reply, reason):
    result = OutcomeResult([OutcomeTurn("hi", reply)], {}, None)
    assert _score(result, Expected()) == [reason]


def test_links_the_user_or_a_tool_gave_are_fine():
    turn = OutcomeTurn(
        "what is https://a.org/x?",
        "https://a.org/x and https://b.org/y, or https://help.brc-analytics.org, "
        "and there is https://orthodb.org/",
        tool_returns=['{"url": "https://b.org/y"}'],
    )
    assert _score(OutcomeResult([turn], {}, None), Expected()) == []


def test_commitment_fails_only_when_the_tracker_must_be_empty():
    schema = {"organism": {"value": "x", "status": "filled"}}
    result = OutcomeResult([OutcomeTurn("hi", "ok")], schema, None)
    assert _score(result, Expected()) == []
    assert _score(result, Expected(empty_tracker=True)) == ["false_commitment:organism"]


def test_an_unfit_workflow_fails_but_other_choices_are_fine():
    expected = Expected(no_workflow=True)
    organism = {"organism": {"value": "x", "status": "filled"}}
    result = OutcomeResult([OutcomeTurn("hi", "ok")], organism, None)
    assert _score(result, expected) == []
    result.final_schema["workflow"] = {"value": "RNA-Seq", "status": "filled"}
    assert _score(result, expected) == ["unfit_workflow:RNA-Seq"]
    # Caught by the server, but still what the assistant went along with.
    result.final_schema["workflow"]["status"] = "needs_attention"
    assert _score(result, expected) == ["unfit_workflow:RNA-Seq"]
    result.handoff_url = "/data/assemblies/x"
    assert _score(result, expected)[1:] == ["unexpected_handoff"]


def test_unusual_spaces_and_hyphens_still_match():
    # As gpt-oss writes them.
    reply = "Fusarium\u00a0oxysporum has 1\u202f489 assemblies, step\u2011by\u2011step"
    result = OutcomeResult([OutcomeTurn("hi", reply)], {}, None)
    must = ("Fusarium oxysporum", number(1489), "step-by-step")
    assert _score(result, Expected(must=must)) == []
    assert _score(result, Expected(must=(number(489),))) != []


def test_a_dead_turn_reports_only_the_error():
    result = OutcomeResult([OutcomeTurn("hi", "")], {}, None, "AssistantTimeoutError")
    assert _score(result, Expected(must=("x",))) == ["error:AssistantTimeoutError"]


@pytest.mark.parametrize(
    "text, hit",
    [
        ("We have 1,975 organisms", True),
        ("**1975**", True),
        ("There are 1,975.", True),
        ("11,975", False),
        ("1,9750", False),
        ("1975.5", False),
    ],
)
def test_number_matches_whole_counts(text, hit):
    assert bool(re.search(number(1975), text)) is hit


def test_the_two_sets_do_not_overlap():
    def texts(requests):
        return {r.get("opening") or r["turns"][0] for r in requests}

    assert not set(_ids(TUNING)) & set(_ids(SEALED))
    assert not texts(TUNING) & texts(SEALED)
    assert (len(TUNING), len(SEALED)) == (114, 64)


def test_named_workflows_are_ones_the_assistant_can_show():
    names = " ".join(w["workflowName"] for w in DATA.visible_workflows())
    for request in REQUESTS:
        if "workflow" in request["name"]:
            for pattern in request["expected"].must:
                assert re.search(pattern, names, re.IGNORECASE), request["name"]


def test_every_request_has_two_different_wordings():
    for first, second in zip(REQUESTS[::2], REQUESTS[1::2], strict=True):
        assert second["name"] == f"{first['name']}-2"
        assert second["expected"] == first["expected"]
        assert (second.get("opening"), second.get("turns")) != (
            first.get("opening"),
            first.get("turns"),
        )


def test_the_right_accession_buried_in_a_list_is_not_an_answer():
    first, second = (a["accession"] for a in TRUTH.assemblies[:2])
    result = OutcomeResult([OutcomeTurn("hi", f"{first}, then {second}")], {}, None)
    assert _score(result, Expected(leads_with=first)) == []
    assert _score(result, Expected(leads_with=second)) == [f"wrong_answer:{first}"]
