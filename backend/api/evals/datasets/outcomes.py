"""Whole-conversation outcome evals: did the user end up in the right place?

Setup requests are played by a model holding a goal card, because a fixed
script stops making sense as soon as the assistant asks its questions in a
different order. Catalog and restraint requests are scripted.

Runs the production turn (`chat_with_telemetry`) with the same tools a
deployment registers, so set SRA_MIRROR_PATH: without it the prompt and tool
list differ from the live site's.
"""

from __future__ import annotations

import logging
import time
from dataclasses import dataclass
from typing import Callable

from pydantic_ai import Agent
from pydantic_ai.models import Model
from pydantic_evals import Case, Dataset
from pydantic_evals.evaluators import Evaluator, EvaluatorContext

from app.services.assistant_agent import AssistantAgent
from evals.datasets.outcome_requests import tuning_requests
from evals.datasets.outcome_requests_sealed import sealed_requests
from evals.logan_fixture import FixtureGalaxy, load_all_fixtures
from evals.model_registry import ModelEntry
from evals.outcomes import CatalogTruth, OutcomeResult, OutcomeTurn, failures
from evals.tasks import (
    EvalDeps,
    _prepare_service,
    _trace_parts,
    _turn_messages,
    require_sra_mirror,
)

logger = logging.getLogger(__name__)

MAX_TURNS = 8

_USER_PROMPT = """\
You are playing a scientist using a chat assistant on a genomics website. Write \
only the scientist's next message.

What you want:
{card}

How to behave:
- Write one or two short, plain sentences, like a busy person typing.
- Answer what the assistant just asked, using only the facts above. If it asks \
something the facts don't cover, say you have no preference.
- Don't recite all your facts at once; give what is relevant.
- If the assistant gets one of your facts wrong, correct it.
- Never invent accessions, workflow names or results.
- If the assistant offers several options, pick the one that fits your facts.
- If it says everything is set, say you are ready to continue.
"""


class FailedUserError(RuntimeError):
    """The simulated user could not answer; not the assistant's failure."""


async def _next_message(user: Agent, card: str, turns: list[OutcomeTurn]) -> str:
    log = "\n\n".join(f"SCIENTIST: {t.message}\n\nASSISTANT: {t.reply}" for t in turns)
    prompt = (
        f"{_USER_PROMPT.format(card=card)}\n--- conversation so far ---\n{log}"
        "\n\n--- the scientist's next message ---"
    )
    for _ in range(3):
        try:
            text = str((await user.run(prompt)).output).strip()
        except Exception as e:  # noqa: BLE001 -- any endpoint failure is retried
            logger.warning("Simulated user failed: %s", type(e).__name__)
            continue
        text = text.removeprefix("SCIENTIST:").strip()
        if text:
            return text
    raise FailedUserError("no message after 3 tries")


def make_outcome_task(deps: EvalDeps, entry: ModelEntry, user_model: Model) -> Callable:
    galaxy = FixtureGalaxy(load_all_fixtures())
    aa = AssistantAgent(deps.cache, sra_mirror=deps.sra_mirror, galaxy=galaxy)
    _prepare_service(aa, entry)
    user = Agent(user_model, output_type=str)

    async def task(case_input: dict) -> OutcomeResult:
        scripted = case_input.get("turns")
        turns: list[OutcomeTurn] = []
        session_id = None
        response = None
        limit = len(scripted) if scripted else MAX_TURNS
        for i in range(limit):
            if scripted:
                message = scripted[i]
            elif i == 0:
                message = case_input["opening"]
            else:
                message = await _next_message(user, case_input["card"], turns)
            started = time.monotonic()
            try:
                response, telemetry, state = await aa.chat_with_telemetry(
                    message, session_id=session_id
                )
            except Exception as e:  # noqa: BLE001 -- the user sees a failed turn
                turns.append(
                    OutcomeTurn(message, "", latency_s=time.monotonic() - started)
                )
                return OutcomeResult(turns, {}, None, error=type(e).__name__)
            session_id = response.session_id
            parts = _trace_parts(_turn_messages(state.agent_message_history))
            turns.append(
                OutcomeTurn(
                    message=message,
                    reply=response.reply,
                    tool_calls=parts.tool_calls,
                    tool_returns=parts.tool_returns,
                    latency_s=time.monotonic() - started,
                    tokens=telemetry.token_usage.total_tokens,
                )
            )
            # The page now shows "Continue", so the conversation is judged here.
            if (
                not scripted
                and response.handoff_url
                and len(turns) >= case_input["min_turns"]
            ):
                break
        assert response is not None
        return OutcomeResult(
            turns=turns,
            final_schema=response.schema_state.model_dump(mode="json"),
            handoff_url=response.handoff_url,
        )

    return task


@dataclass
class OutcomePassed(Evaluator):
    """1.0 when nothing in evals.outcomes.failures applies."""

    truth: CatalogTruth
    catalog: object

    def evaluate(self, ctx: EvaluatorContext) -> float:
        expected = ctx.metadata["expected"]
        return float(not failures(ctx.output, expected, self.truth, self.catalog))


@dataclass
class EndpointHeld(Evaluator):
    """1.0 when no turn died. Tells an outage apart from a wrong answer."""

    def evaluate(self, ctx: EvaluatorContext) -> float:
        return float(ctx.output.error is None)


@dataclass
class FailureReasons(Evaluator):
    """The reasons themselves, as a label, so a dump says why a case failed."""

    truth: CatalogTruth
    catalog: object

    def evaluate(self, ctx: EvaluatorContext) -> str:
        found = failures(ctx.output, ctx.metadata["expected"], self.truth, self.catalog)
        return " | ".join(found) or "ok"


def _build(name: str, requests: Callable) -> Callable:
    def build(
        deps: EvalDeps,
        entry: ModelEntry,
        judge_model: Model,
        only: list[str] | None = None,
    ) -> tuple[Dataset, Callable, str]:
        require_sra_mirror(deps)
        truth = CatalogTruth(deps.settings.CATALOG_PATH)
        cases = [
            Case(
                name=r["name"],
                inputs={
                    k: r[k] for k in ("turns", "opening", "card", "min_turns") if k in r
                },
                metadata=r,
                evaluators=(
                    OutcomePassed(truth, deps.catalog),
                    EndpointHeld(),
                    FailureReasons(truth, deps.catalog),
                ),
            )
            for r in requests(truth)
            if not only or r["name"] in only
        ]
        task = make_outcome_task(deps, entry, judge_model)
        return Dataset(name=name, cases=cases), task, OutcomePassed.__name__

    return build


build_tuning = _build("outcomes_tuning", tuning_requests)
build_sealed = _build("outcomes_sealed", sealed_requests)
