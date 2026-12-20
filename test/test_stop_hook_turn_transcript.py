"""A dashboard Stop hook reads the whole turn as ``turn_transcript``, redacted in full.

The list holds the text the agent showed between its tool calls and each finished
call, in order, so a Stop gate can check the notes and the tool results, not only
the final segment in ``assistant_text``. Like ``assistant_text`` it is redacted
whatever the owner's setting, and each output is cut as a PostToolUse hook's is.
"""

from __future__ import annotations

import pytest
import turn_harness
from turn_harness import TurnScript, run_turn

from kiro_crew import redaction_seams
from kiro_crew.acp.types import (
    EVENT_COMPLETE,
    EVENT_TEXT_CHUNK,
    EVENT_TOOL_CALL,
    EVENT_TOOL_RESULT,
    STOP_REASON_END_TURN,
    AcpEvent,
)
from kiro_crew.hook_output import HOOK_OUTPUT_CHAR_CAP
from kiro_crew.hooks import HOOK_EVENT_STOP
from kiro_crew.testing.synthetic_credentials import github_classic


@pytest.mark.asyncio
async def test_the_stop_hook_reads_the_turn_in_order_redacted_and_cut(monkeypatch):
    token = github_classic(seed=56107)
    fired: list[tuple[object, tuple, dict]] = []

    async def record(self, event, *args, **kwargs):
        fired.append((event, args, kwargs))
        return []

    monkeypatch.setattr(turn_harness._NoHooks, "fire", record)
    # The owner's redaction off: the turn's chat seam passes text as written.
    monkeypatch.setattr(redaction_seams, "_redaction_off", True)
    output = f"key {token} " + "x" * (HOOK_OUTPUT_CHAR_CAP + 500)
    events = [
        AcpEvent(kind=EVENT_TEXT_CHUNK, text="Reading the config first."),
        AcpEvent(
            kind=EVENT_TOOL_CALL, tool_call_id="t1", title=f"cat {token}.txt", tool_kind="read"
        ),
        AcpEvent(
            kind=EVENT_TOOL_RESULT,
            tool_call_id="t1",
            tool_output=output,
            tool_final=True,
            tool_status="completed",
        ),
        AcpEvent(kind=EVENT_TEXT_CHUNK, text="The config is fine."),
        AcpEvent(kind=EVENT_COMPLETE, stop_reason=STOP_REASON_END_TURN),
    ]

    await run_turn(TurnScript(events=events))

    stops = [kwargs for event, _, kwargs in fired if event == HOOK_EVENT_STOP]
    assert len(stops) == 1, [event for event, _, _ in fired]
    transcript = stops[0].get("turn_transcript")
    assert isinstance(transcript, list), sorted(stops[0])
    assert token not in repr(transcript)
    assert [entry["type"] for entry in transcript] == ["text", "tool", "text"]
    assert "Reading the config first." in transcript[0]["text"]
    assert transcript[1]["tool_name"].startswith("cat ")
    response = transcript[1]["tool_response"]
    assert response["output"].startswith("key ")
    assert len(response["output"]) == HOOK_OUTPUT_CHAR_CAP
    assert response["truncated"] is True
    assert "The config is fine." in transcript[2]["text"]
