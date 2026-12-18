"""Saved chats keep pydantic-ai's serialized message history, so a pydantic-ai
upgrade still has to load what an older version wrote. The fixture was written
by pydantic-ai 1.107.12 the same way the app saves it:
to_jsonable_python(result.all_messages())."""

import json
from pathlib import Path

from pydantic_ai import Agent
from pydantic_ai.messages import ModelMessagesTypeAdapter, ModelResponse, TextPart
from pydantic_ai.models.function import FunctionModel

HISTORY = Path(__file__).parent / "data" / "assistant_history_pydantic_ai_v1.json"


def test_history_saved_by_pydantic_ai_v1_still_loads_and_continues():
    messages = ModelMessagesTypeAdapter.validate_python(json.loads(HISTORY.read_text()))

    assert len(messages) == 8
    assert {part.part_kind for m in messages for part in m.parts} == {
        "retry-prompt",
        "system-prompt",
        "text",
        "tool-call",
        "tool-return",
        "user-prompt",
    }

    seen: list[int] = []

    def model(history, info):
        seen.append(len(history))
        return ModelResponse(parts=[TextPart("ok")])

    result = Agent(FunctionModel(model)).run_sync(
        "One more question.", message_history=messages
    )

    assert result.output == "ok"
    # The whole saved history reached the model, plus the new prompt.
    assert seen == [len(messages) + 1]
