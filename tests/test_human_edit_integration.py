from __future__ import annotations

import hashlib

import pytest

from config import EVENT_RECORD_PATH
from scripts.run_demo import run_scenario_b


@pytest.mark.integration
def test_coordinator_edit_is_rechecked_and_writer_restores_facts(
    integration_services: None,
) -> None:
    original_hash = hashlib.sha256(EVENT_RECORD_PATH.read_bytes()).hexdigest()
    result = run_scenario_b()
    history = result["approved_state"]["revision_history"]
    assert history[0]["verdict"] == "PASS"
    assert history[1]["source"] == "Coordinator"
    assert history[1]["verdict"] == "FAIL"
    assert any(item["field"] == "venue" for item in history[1]["discrepancies"])
    assert history[2]["source"] == "Writer"
    assert history[2]["verdict"] == "PASS"
    assert result["approved_state"]["final_status"] == "APPROVED"
    assert result["approved_state"]["record_hash"] == original_hash
    assert hashlib.sha256(EVENT_RECORD_PATH.read_bytes()).hexdigest() == original_hash


@pytest.mark.integration
def test_reject_decision_sets_rejected_state(integration_services: None) -> None:
    from schemas import load_event_record
    from workflow.graph import resume_workflow, start_workflow

    record, _ = load_event_record(EVENT_RECORD_PATH)
    draft = (
        f"{record.event_name}. Date & time: {record.date}, {record.start_time} to "
        f"{record.end_time}. Venue: {record.venue}. Entry fee: {record.entry_fee}. "
        f"Registration deadline: {record.registration_deadline}. Join us!"
    )
    thread_id, state = start_workflow(initial_draft=draft)
    assert state["final_status"] == "PENDING_APPROVAL"
    rejected = resume_workflow(thread_id, {"decision": "REJECT"})
    assert rejected["final_status"] == "REJECTED"
