"""Tests for Current Approved Event Record, revision history, and transactional approvals."""

from __future__ import annotations

import hashlib
import uuid
from pathlib import Path

import pytest
from streamlit.testing.v1 import AppTest

import config
from checker.comparator import compare_draft
from schemas import EventRecord, FactCheckReport, load_event_record
from workflow import graph as workflow_graph
from workflow import nodes as workflow_nodes
from workflow.record_store import (
    commit_approved_record,
    get_approved_record_history,
    get_current_approved_record,
    get_original_record,
)


def _formatted_draft(record: EventRecord, invitation: str = "Join us!") -> str:
    return (
        f"# {record.event_name}\n\n"
        f"**Event:** {record.event_name}\n"
        f"**Date & time:** {record.date}, {record.start_time} to {record.end_time}\n"
        f"**Venue:** {record.venue}\n"
        f"**Entry fee:** {record.entry_fee}\n"
        f"**Registration deadline:** {record.registration_deadline}\n\n"
        f"{invitation}"
    )


@pytest.fixture
def isolated_db(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    db_path = tmp_path / "test_checkpoints.sqlite"
    monkeypatch.setattr(config, "WORKFLOW_DB_PATH", db_path)
    workflow_graph.reset_graph_cache()
    yield db_path
    workflow_graph.reset_graph_cache()


def _install_deterministic_a2a(monkeypatch: pytest.MonkeyPatch) -> list[tuple[EventRecord, str]]:
    calls: list[tuple[EventRecord, str]] = []

    def fake_verify(
        record: EventRecord,
        draft: str,
        *,
        request_id: str | None = None,
    ) -> FactCheckReport:
        calls.append((record, draft))
        result = compare_draft(record, draft)
        return FactCheckReport(
            request_id=request_id or str(uuid.uuid4()),
            verdict="PASS" if not result.discrepancies else "FAIL",
            discrepancies=list(result.discrepancies),
            missing_details=list(result.missing_details),
            unsupported_claims=[],
            explanation="Deterministic test check.",
        )

    monkeypatch.setattr(workflow_nodes, "verify_over_a2a", fake_verify)
    return calls


def test_approval_updates_current_record_and_subsequent_generation_uses_it(
    isolated_db: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    original_record, original_hash = get_original_record()
    initial_approved = get_current_approved_record(isolated_db)
    assert initial_approved.revision_number == 0
    assert initial_approved.record == original_record
    assert get_approved_record_history(isolated_db) == []

    a2a_calls = _install_deterministic_a2a(monkeypatch)
    monkeypatch.setattr(
        workflow_nodes,
        "draft_announcement",
        lambda rec, *, tone="Professional", previous_draft=None, discrepancies=None: _formatted_draft(
            rec, f"Drafted in {tone} tone."
        ),
    )

    updated_candidate = original_record.model_copy(
        update={"venue": "Auditorium A", "entry_fee": "₹150"}
    )
    thread_1, pending = workflow_graph.start_workflow(
        tone="Formal",
        candidate_record=updated_candidate,
    )
    assert pending["final_status"] == "PENDING_APPROVAL"
    # Before coordinator approval, Current Approved Event Record must still be unchanged.
    assert get_current_approved_record(isolated_db).revision_number == 0
    assert get_current_approved_record(isolated_db).record == original_record

    approved_state = workflow_graph.resume_workflow(thread_1, {"decision": "APPROVE"})
    assert approved_state["final_status"] == "APPROVED"
    assert approved_state["approved_record_revision"] == 1

    # Original event record on disk remains completely untouched.
    disk_record, disk_hash = load_event_record(config.EVENT_RECORD_PATH)
    assert disk_record == original_record
    assert disk_hash == original_hash

    # Current Approved Event Record is updated.
    current = get_current_approved_record(isolated_db)
    assert current.revision_number == 1
    assert current.record == updated_candidate
    assert current.source_thread_id == thread_1
    assert current.approved_announcement == approved_state["current_draft"]

    # Revision history captures previous record, new record, timestamp, revision, announcement.
    history = get_approved_record_history(isolated_db)
    assert len(history) == 1
    assert history[0].revision_number == 1
    assert history[0].previous_record == original_record
    assert history[0].approved_record == updated_candidate
    assert history[0].approval_timestamp == approved_state["approval_timestamp"]
    assert history[0].approved_announcement == approved_state["current_draft"]
    assert history[0].thread_id == thread_1

    # Subsequent workflow without candidate_record uses the updated Current Approved Event Record.
    a2a_calls.clear()
    thread_2, next_state = workflow_graph.start_workflow(tone="Friendly")
    assert next_state["base_approved_revision"] == 1
    assert EventRecord.model_validate(next_state["record"]) == updated_candidate
    assert "Auditorium A" in next_state["current_draft"]
    assert "₹150" in next_state["current_draft"]
    assert a2a_calls[-1][0] == updated_candidate

    # Second approval increments revision and preserves first approved record as previous_record.
    second_candidate = updated_candidate.model_copy(update={"venue": "Main Quad"})
    thread_3, _ = workflow_graph.start_workflow(candidate_record=second_candidate)
    workflow_graph.resume_workflow(thread_3, {"decision": "APPROVE"})
    history = get_approved_record_history(isolated_db)
    assert [item.revision_number for item in history] == [1, 2]
    assert history[1].previous_record == updated_candidate
    assert history[1].approved_record == second_candidate
    assert get_current_approved_record(isolated_db).record == second_candidate
    assert thread_2 != thread_3


def test_regeneration_editing_failed_check_and_rejection_do_not_update_record(
    isolated_db: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    original_record, _ = get_original_record()
    _install_deterministic_a2a(monkeypatch)
    monkeypatch.setattr(
        workflow_nodes,
        "draft_announcement",
        lambda rec, *, tone="Professional", previous_draft=None, discrepancies=None: _formatted_draft(
            rec, f"Generated in {tone} tone."
        ),
    )

    candidate = original_record.model_copy(update={"venue": "Innovation Lab"})
    thread_id, state = workflow_graph.start_workflow(candidate_record=candidate)
    assert state["final_status"] == "PENDING_APPROVAL"
    assert get_current_approved_record(isolated_db).revision_number == 0

    # 1. Regeneration does not update the record.
    state = workflow_graph.resume_workflow(
        thread_id,
        {
            "decision": "REGENERATE",
            "edit_text": state["current_draft"],
            "tone": "Formal",
        },
    )
    assert state["final_status"] == "PENDING_APPROVAL"
    assert get_current_approved_record(isolated_db).revision_number == 0

    # 2. Coordinator edit introducing a fact mismatch fails A2A check and does not update record.
    bad_edit = state["current_draft"].replace("Innovation Lab", "Wrong Room 99")
    state = workflow_graph.resume_workflow(
        thread_id,
        {"decision": "REQUEST_EDITS", "edit_text": bad_edit},
    )
    assert state["final_status"] == "NEEDS_REVIEW"
    assert state["latest_report"]["verdict"] == "FAIL"
    assert get_current_approved_record(isolated_db).revision_number == 0

    # 3. Rejection does not update the record.
    state = workflow_graph.resume_workflow(thread_id, {"decision": "REJECT"})
    assert state["final_status"] == "REJECTED"
    assert get_current_approved_record(isolated_db).revision_number == 0
    assert get_current_approved_record(isolated_db).record == original_record
    assert get_approved_record_history(isolated_db) == []

    # 4. Exhausted auto-revisions (UNRESOLVED_DISCREPANCIES) does not update the record.
    bad_seed = _formatted_draft(original_record).replace("Seminar Hall 2", "Wrong Hall")
    monkeypatch.setattr(
        workflow_nodes,
        "draft_announcement",
        lambda rec, **kwargs: bad_seed,
    )
    _, unresolved = workflow_graph.start_workflow(initial_draft=bad_seed)
    assert unresolved["final_status"] == "UNRESOLVED_DISCREPANCIES"
    assert get_current_approved_record(isolated_db).revision_number == 0
    assert get_approved_record_history(isolated_db) == []


def test_transactional_rollback_prevents_partial_corruption(
    isolated_db: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    original_record, original_hash = get_original_record()
    updated_record = original_record.model_copy(update={"venue": "Lecture Hall 5"})
    passing_draft = _formatted_draft(updated_record)
    report = FactCheckReport(
        request_id="tx-test-1",
        verdict="PASS",
        explanation="All facts verified.",
    )

    def fail_mid_transaction(_conn) -> None:
        raise RuntimeError("Simulated disk failure after history insert.")

    with pytest.raises(RuntimeError, match="Simulated disk failure"):
        commit_approved_record(
            approved_record=updated_record,
            approved_announcement=passing_draft,
            report=report,
            thread_id="tx-thread",
            expected_original_hash=original_hash,
            db_path=isolated_db,
            before_commit_hook=fail_mid_transaction,
        )

    # Both tables must have rolled back cleanly.
    current = get_current_approved_record(isolated_db)
    assert current.revision_number == 0
    assert current.record == original_record
    assert get_approved_record_history(isolated_db) == []

    # Also verify workflow approval fails atomically if record commit raises inside final_status_node.
    _install_deterministic_a2a(monkeypatch)
    monkeypatch.setattr(
        workflow_nodes,
        "draft_announcement",
        lambda rec, **kwargs: _formatted_draft(rec),
    )
    thread_id, _ = workflow_graph.start_workflow(candidate_record=updated_record)

    def fail_commit(**kwargs):
        raise OSError("Simulated database write error")

    monkeypatch.setattr(workflow_nodes, "commit_approved_record", fail_commit)
    with pytest.raises(OSError, match="Simulated database write error"):
        workflow_graph.resume_workflow(thread_id, {"decision": "APPROVE"})

    # Neither the record store nor the workflow final status was left as APPROVED.
    assert get_current_approved_record(isolated_db).revision_number == 0
    assert get_approved_record_history(isolated_db) == []
    snapshot = workflow_graph.get_graph(isolated_db).get_state(
        workflow_graph.thread_config(thread_id)
    )
    assert snapshot.values.get("final_status") != "APPROVED"


def test_ui_clearly_distinguishes_original_current_approved_and_draft(
    isolated_db: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    original_record, original_hash = get_original_record()
    updated_record = original_record.model_copy(update={"venue": "Senate Chamber"})
    commit_approved_record(
        approved_record=updated_record,
        approved_announcement=_formatted_draft(updated_record),
        report=FactCheckReport(
            request_id="ui-test-req",
            verdict="PASS",
            explanation="Verified.",
        ),
        thread_id="ui-test-thread",
        expected_original_hash=original_hash,
        db_path=isolated_db,
    )

    app_path = Path(__file__).parents[1] / "ui" / "app.py"
    at = AppTest.from_file(app_path, default_timeout=15)
    at.run()
    assert not at.exception

    markdown_text = "\n".join(item.value for item in at.markdown)
    subheader_text = "\n".join(item.value for item in at.subheader)
    assert "Original Event Record (Immutable Source)" in markdown_text
    assert "Current Approved Event Record (Active Source)" in markdown_text
    assert "Draft Announcement" in subheader_text
    # Ensure both original and updated records appear distinctly in JSON blocks.
    json_blobs = [item.value for item in at.json]
    assert any("Seminar Hall 2" in blob for blob in json_blobs)
    assert any("Senate Chamber" in blob for blob in json_blobs)
    assert hashlib.sha256(config.EVENT_RECORD_PATH.read_bytes()).hexdigest() == original_hash


def test_ui_new_announcement_from_draft_edits_creates_new_thread(
    isolated_db: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _install_deterministic_a2a(monkeypatch)
    monkeypatch.setattr(
        workflow_nodes,
        "draft_announcement",
        lambda rec, *, tone="Professional", previous_draft=None, discrepancies=None: _formatted_draft(
            rec, f"Invitation in {tone} tone."
        ),
    )

    initial_thread, _ = workflow_graph.start_workflow(tone="Professional")
    app_path = Path(__file__).parents[1] / "ui" / "app.py"
    at = AppTest.from_file(app_path, default_timeout=15)
    at.session_state["thread_id"] = initial_thread
    at.run()
    assert not at.exception

    edited_text = (
        "# Hackathon Event\n\n"
        "**Event:** Hackathon Event\n"
        "**Date & time:** 30 November 2026, 10:00 AM to 12:00 PM\n"
        "**Venue:** Seminar Hall 3\n"
        "**Entry fee:** Free\n"
        "**Registration deadline:** 25 November 2026\n\n"
        "Join us!"
    )
    at.text_area[0].set_value(edited_text)
    new_from_edits_btn = next(
        btn for btn in at.button if btn.label == "New announcement from edits"
    )
    new_from_edits_btn.click().run()
    assert not at.exception

    new_thread = at.session_state["thread_id"]
    assert new_thread != initial_thread
    new_state = workflow_graph.get_graph(isolated_db).get_state(
        workflow_graph.thread_config(new_thread)
    ).values
    assert new_state["record"]["event_name"] == "Hackathon Event"
    assert new_state["record"]["venue"] == "Seminar Hall 3"
    assert "Hackathon Event" in new_state["current_draft"]
    # Current Approved Event Record must still be at revision 0 until approved.
    assert get_current_approved_record(isolated_db).revision_number == 0


@pytest.mark.integration
def test_live_approval_updates_record_and_subsequent_writer_uses_it(
    integration_services: None,
    isolated_db: Path,
) -> None:
    original_record, original_hash = get_original_record()
    updated_candidate = original_record.model_copy(
        update={"venue": "Seminar Hall 3", "entry_fee": "₹200"}
    )

    thread_1, pending = workflow_graph.start_workflow(
        tone="Professional",
        candidate_record=updated_candidate,
    )
    assert pending["final_status"] == "PENDING_APPROVAL"
    assert pending["latest_report"]["verdict"] == "PASS"

    approved = workflow_graph.resume_workflow(thread_1, {"decision": "APPROVE"})
    assert approved["final_status"] == "APPROVED"
    assert get_current_approved_record(isolated_db).record == updated_candidate

    # Subsequent real Writer + real A2A Fact Checker run uses the newly approved record.
    thread_2, next_pending = workflow_graph.start_workflow(tone="Friendly")
    assert next_pending["base_approved_revision"] == 1
    assert EventRecord.model_validate(next_pending["record"]) == updated_candidate
    assert "Seminar Hall 3" in next_pending["current_draft"]
    assert "200" in next_pending["current_draft"]
    assert next_pending["latest_report"]["verdict"] == "PASS"
    assert thread_2 != thread_1
    assert hashlib.sha256(config.EVENT_RECORD_PATH.read_bytes()).hexdigest() == original_hash
