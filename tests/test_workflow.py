from __future__ import annotations

import hashlib
from pathlib import Path

import pytest

from config import EVENT_RECORD_PATH
from schemas import FactCheckReport, load_event_record
from workflow import nodes
from workflow.nodes import (
    RecordIntegrityError,
    assert_approval_allowed,
    assert_record_integrity,
    check_verdict_node,
    coordinator_approval_node,
    route_after_coordinator,
    writer_node,
)

RECORD_PATH = Path(__file__).parents[1] / "data" / "event_record.json"


def _failed_state() -> dict:
    record, record_hash = load_event_record(RECORD_PATH)
    return {
        "record": record.model_dump(mode="json"),
        "record_hash": record_hash,
        "latest_report": FactCheckReport(
            request_id="unit-test",
            verdict="FAIL",
            discrepancies=[
                {
                    "field": "venue",
                    "expected": "Seminar Hall 2",
                    "found": "Seminar Hall 1",
                    "type": "mismatch",
                }
            ],
            explanation="Unit test state.",
        ).model_dump(mode="json"),
        "pending_source": "Writer",
        "auto_revisions": 3,
    }


def test_revision_cap_stops_after_three_automatic_revisions() -> None:
    result = check_verdict_node(_failed_state())
    assert result["next_route"] == "STOP"
    assert result["final_status"] == "UNRESOLVED_DISCREPANCIES"


def test_failed_revision_cannot_be_approved() -> None:
    with pytest.raises(ValueError, match="latest revision does not have PASS"):
        assert_approval_allowed(_failed_state())


def test_record_state_tampering_aborts_with_integrity_error() -> None:
    state = _failed_state()
    state["record"]["venue"] = "Changed venue"
    with pytest.raises(RecordIntegrityError, match="differs from the official"):
        assert_record_integrity(state)


def test_official_record_hash_is_stable() -> None:
    raw_hash = hashlib.sha256(EVENT_RECORD_PATH.read_bytes()).hexdigest()
    _, state_hash = load_event_record(EVENT_RECORD_PATH)
    assert state_hash == raw_hash


def test_writer_uses_selected_tone(monkeypatch: pytest.MonkeyPatch) -> None:
    record, record_hash = load_event_record(EVENT_RECORD_PATH)
    received: dict[str, str] = {}

    def fake_draft(record_arg, *, tone: str = "Professional") -> str:
        received["tone"] = tone
        return "Join us for this event."

    monkeypatch.setattr(nodes, "draft_announcement", fake_draft)
    result = writer_node(
        {
            "record": record.model_dump(mode="json"),
            "record_hash": record_hash,
            "tone": "Friendly",
        }
    )

    assert received["tone"] == "Friendly"
    assert result["current_draft"] == "Join us for this event."


def test_regenerate_routes_edited_text_through_writer(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    record, record_hash = load_event_record(EVENT_RECORD_PATH)
    state = {
        "record": record.model_dump(mode="json"),
        "record_hash": record_hash,
        "tone": "Professional",
        "current_draft": "A checked draft.",
        "latest_report": FactCheckReport(
            request_id="unit-test",
            verdict="PASS",
            explanation="Unit test state.",
        ).model_dump(mode="json"),
        "revision_history": [],
        "auto_revisions": 3,
    }
    monkeypatch.setattr(
        nodes,
        "interrupt",
        lambda _: {
            "decision": "REGENERATE",
            "edit_text": "My edited wording.",
            "tone": "Formal",
        },
    )

    result = coordinator_approval_node(state)

    assert result["current_draft"] == "My edited wording."
    assert result["tone"] == "Formal"
    assert result["auto_revisions"] == 0
    assert route_after_coordinator({**state, **result}) == "REGENERATE"


def test_writer_extracts_first_non_empty_invitation_line(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from types import SimpleNamespace
    from agents import writer_agent

    record, _ = load_event_record(EVENT_RECORD_PATH)

    class FakeCrew:
        def __init__(self, *args, **kwargs) -> None:
            pass

        def kickoff(self, inputs=None):
            return SimpleNamespace(raw='"\nWe warmly invite you to join us!\nSecond line.')

    monkeypatch.setattr(writer_agent, "Agent", lambda *a, **kw: object())
    monkeypatch.setattr(writer_agent, "Task", lambda *a, **kw: object())
    monkeypatch.setattr(writer_agent, "Crew", FakeCrew)

    draft = writer_agent.draft_announcement(record, tone="Formal")
    assert draft.endswith("We warmly invite you to join us!")
    assert "Second line." not in draft


def test_agent_card_uses_configured_a2a_url() -> None:
    from a2a_server.fact_checker_server import build_agent_card
    from config import A2A_URL

    card = build_agent_card()
    assert card.supported_interfaces[0].url == f"{A2A_URL}/"

